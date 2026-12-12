"""Sarvam Saaras realtime streaming ASR adapter, behind the streaming speech protocol.

Follows Sarvam's realtime speech-to-text WebSocket documentation. The API key is sent only in
the ``API-SUBSCRIPTION-KEY`` header (never in the URL) and is never logged or included in any
exception message. Transcript text and audio are never logged either.
"""

import asyncio
import base64
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from aura_api.providers.speech.streaming import (
    StreamingProviderError,
    StreamingTranscriptEvent,
    receive_unless_interrupted,
)

logger = logging.getLogger("aura_api.speech.sarvam")
_TRANSPORT_LOGGER = logging.getLogger("aura_api.speech.sarvam.transport")
_TRANSPORT_LOGGER.setLevel(logging.WARNING)

_KEY_HEADER = re.compile(r"(?i)(api-subscription-key\S*:?\s*)\S+")


class _RedactApiKey(logging.Filter):
    """websockets logs request headers at DEBUG; make sure the key can never appear there."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _KEY_HEADER.sub(r"\g<1>REDACTED", record.getMessage())
        record.args = None
        return True


_TRANSPORT_LOGGER.addFilter(_RedactApiKey())

DEFAULT_BASE_URL = "wss://api.sarvam.ai"
_PATH = "/speech-to-text-realtime/ws"
DEFAULT_MODEL = "saaras:v4"
# `codemix` keeps English words in Latin script and Indic words in native script, which is what
# Tamil+English style speech needs. `translate` is deliberately not allowed: AURA must not
# translate the user's speech into English.
ALLOWED_MODES = ("transcribe", "verbatim", "translit", "codemix")
DEFAULT_MODE = "codemix"

# Language codes from Sarvam's realtime documentation (plus "auto" for detection).
SUPPORTED_LANGUAGE_CODES = (
    "en-IN hi-IN bn-IN kn-IN ml-IN mr-IN or-IN pa-IN ta-IN te-IN gu-IN as-IN ur-IN ne-IN "
    "kok-IN ks-IN sd-IN sa-IN sat-IN mni-IN brx-IN mai-IN doi-IN"
).split()

_LOCALE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$")
_ERROR_CODE_PATTERN = re.compile(r"^[a-z_]{1,40}$")


def resolve_language_code(locale: str | None) -> str | None:
    """Map a BCP 47 tag to a Sarvam code. ``None``/blank/``auto`` mean automatic detection.

    Returns ``None`` for languages Sarvam does not list (for example Tulu), so the caller can
    report them as unsupported instead of guessing.
    """
    if locale is None:
        return "auto"
    wanted = locale.strip().replace("_", "-").lower()
    if wanted in ("", "auto", "unknown"):
        return "auto"
    for code in SUPPORTED_LANGUAGE_CODES:
        if code.lower() == wanted:
            return code
    primary = wanted.split("-", 1)[0]
    if primary == "od":  # legacy code for Odia
        primary = "or"
    for code in SUPPORTED_LANGUAGE_CODES:
        if code.lower().split("-", 1)[0] == primary:
            return code
    return None


def _clean_locale(value: object) -> str | None:
    if isinstance(value, str) and len(value) <= 35 and _LOCALE_PATTERN.match(value):
        return value
    return None


def _clean_confidence(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if 0.0 <= value <= 1.0 else None


def _fields(message: dict[str, Any]) -> dict[str, Any]:
    """Message fields, tolerating them being nested under ``data``."""
    nested = message.get("data")
    return {**message, **nested} if isinstance(nested, dict) else message


def _error_code(fields: dict[str, Any]) -> str:
    code = fields.get("code")
    return code if isinstance(code, str) and _ERROR_CODE_PATTERN.match(code) else "unknown"


def _log_transport_failure(stage: str, error: Exception) -> None:
    """Log only the failure class and any numeric status/close code."""
    code: object = "-"
    if isinstance(error, InvalidStatus):
        code = error.response.status_code
    elif isinstance(error, ConnectionClosed):
        code = error.rcvd.code if error.rcvd is not None else "-"
    logger.warning("Sarvam STT %s failed: error=%s code=%s", stage, type(error).__name__, code)


class SarvamStreamingSession:
    def __init__(self, connection: ClientConnection, end_grace_seconds: float) -> None:
        self._connection = connection
        self._end_grace_seconds = end_grace_seconds
        self._audio_ended = False
        self._end_requested = asyncio.Event()
        self._closed = False

    async def send_audio(self, pcm: bytes) -> None:
        await self._send({"event": "audio_input", "audio": base64.b64encode(pcm).decode("ascii")})

    async def end_audio(self) -> None:
        if self._audio_ended:
            return
        self._audio_ended = True
        self._end_requested.set()
        await self._send({"event": "end"})

    async def _send(self, message: dict[str, object]) -> None:
        try:
            await self._connection.send(json.dumps(message))
        except WebSocketException as error:
            _log_transport_failure("send", error)
            raise StreamingProviderError("Sarvam connection failed") from None

    async def events(self) -> AsyncIterator[StreamingTranscriptEvent]:
        deadline: float | None = None
        loop = asyncio.get_running_loop()
        while True:
            timeout: float | None = None
            if self._audio_ended:
                if deadline is None:
                    deadline = loop.time() + self._end_grace_seconds
                timeout = max(deadline - loop.time(), 0)
            try:
                raw = await receive_unless_interrupted(
                    self._connection.recv, self._end_requested, timeout
                )
                if raw is None:  # end_audio arrived: start the grace window
                    continue
            except TimeoutError:
                return
            except ConnectionClosed as error:
                if self._audio_ended or self._closed:
                    return
                _log_transport_failure("receive", error)
                raise StreamingProviderError("Sarvam connection closed") from None
            except WebSocketException as error:
                _log_transport_failure("receive", error)
                raise StreamingProviderError("Sarvam connection failed") from None

            try:
                message = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(message, dict):
                continue
            fields = _fields(message)
            kind = message.get("event") or message.get("type")

            if kind == "session.end":
                return
            if kind == "error":
                fatal = fields.get("is_fatal", True) is not False
                logger.warning(
                    "Sarvam STT reported an error: code=%s fatal=%s", _error_code(fields), fatal
                )
                if fatal:
                    raise StreamingProviderError("Sarvam reported an error")
                continue
            if kind in ("transcript.partial", "transcript.final"):
                text = fields.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                is_final = kind == "transcript.final"
                yield StreamingTranscriptEvent(
                    kind="final" if is_final else "interim",
                    text=text.strip(),
                    detected_locale=_clean_locale(fields.get("language")),
                    language_confidence=(
                        _clean_confidence(fields.get("language_confidence")) if is_final else None
                    ),
                )

    async def close(self) -> None:
        self._closed = True
        try:
            await self._connection.close()
        except WebSocketException:
            pass


class SarvamStreamingRecognitionProvider:
    provider_name = "sarvam"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        mode: str = DEFAULT_MODE,
        stream_type: str = "balanced",
        base_url: str = DEFAULT_BASE_URL,
        connect_timeout_seconds: float = 10,
        end_grace_seconds: float = 3,
    ) -> None:
        if mode not in ALLOWED_MODES:
            raise ValueError(f"mode must be one of {', '.join(ALLOWED_MODES)}")
        self._api_key = api_key
        self._model = model
        self._mode = mode
        self._stream_type = stream_type
        self._base_url = base_url.rstrip("/")
        self._connect_timeout_seconds = connect_timeout_seconds
        self._end_grace_seconds = end_grace_seconds

    def supports_locale(self, locale: str | None) -> bool:
        return resolve_language_code(locale) is not None

    async def open_session(self, locale: str | None) -> SarvamStreamingSession:
        code = resolve_language_code(locale)
        if code is None:
            raise StreamingProviderError("Unsupported language")
        query = urlencode(
            {
                "language_code": code,
                "model": self._model,
                "mode": self._mode,
                "stream_type": self._stream_type,
                "endpointing": "vad",
                "encoding": "linear16",
                "sample_rate": 16000,
            }
        )
        try:
            connection = await connect(
                f"{self._base_url}{_PATH}?{query}",
                additional_headers={"API-SUBSCRIPTION-KEY": self._api_key},
                open_timeout=self._connect_timeout_seconds,
                max_size=1_000_000,
                logger=_TRANSPORT_LOGGER,
            )
        except (WebSocketException, OSError, TimeoutError) as error:
            _log_transport_failure("connect", error)
            raise StreamingProviderError("Could not connect to Sarvam") from None
        return SarvamStreamingSession(connection, self._end_grace_seconds)
