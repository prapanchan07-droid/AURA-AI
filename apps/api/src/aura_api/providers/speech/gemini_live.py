"""Gemini Live transcription adapter (WebSocket), behind the streaming speech protocol.

Message shapes follow the official Live transcription documentation. The API key is sent
only in the connection URL, which is never logged or included in any exception message.
"""

import asyncio
import base64
import json
import logging
import re
from collections.abc import AsyncIterator
from urllib.parse import quote

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from aura_api.providers.speech.streaming import (
    StreamingProviderError,
    StreamingTranscriptEvent,
    receive_unless_interrupted,
)

logger = logging.getLogger("aura_api.speech.gemini")
_KEY_IN_URL = re.compile(r"([?&]key=)[^\s&]+")


class _RedactApiKey(logging.Filter):
    """websockets logs the request line, which carries the key, when DEBUG is enabled."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _KEY_IN_URL.sub(r"\g<1>REDACTED", record.getMessage())
        record.args = None
        return True


_TRANSPORT_LOGGER = logging.getLogger("aura_api.speech.gemini.transport")
_TRANSPORT_LOGGER.setLevel(logging.WARNING)
_TRANSPORT_LOGGER.addFilter(_RedactApiKey())

DEFAULT_BASE_URL = "wss://generativelanguage.googleapis.com"
_ENDPOINT = "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
AUDIO_MIME_TYPE = "audio/pcm;rate=16000"

# Language codes from the official table (Tamil is intentionally absent).
SUPPORTED_LANGUAGE_CODES = (
    "af-ZA am-ET ar-EG hy-AM as-IN az-AZ be-BY bn-BD bn-IN bs-BA bg-BG rup-BG my-MM yue-Hant-HK "
    "ca-ES ceb km-KH hr-HR cs-CZ da-DK nl-NL en-GB en-IN en-US et-EE fa-IR fil-PH fi-FI fr-FR "
    "gl-ES ka-GE de-DE el-GR gu-IN ha-NG he-IL hi-IN hu-HU is-IS id-ID it-IT ja-JP jv-ID kea-CV "
    "kn-IN kk-KZ ko-KR ky-KG lv-LV ln-CD lt-LT mk-MK ms-MY ml-IN mt-MT cmn-Hans-CN mr-IN mn-MN "
    "ne-NP nb-NO or-IN pl-PL pt-BR pt-PT pa-IN pa-Guru-IN ro-RO ru-RU sr-RS sd-Arab-IN sk-SK "
    "sl-SI es-419 es-US sw-KE sv-SE tg-TJ te-IN th-TH tr-TR uk-UA uz-UZ vi-VN"
).split()


def resolve_language_code(locale: str | None) -> str | None:
    """Map a BCP 47 tag to a supported code: exact match first, then same primary language."""
    if not locale:
        return None
    wanted = locale.replace("_", "-").lower()
    for code in SUPPORTED_LANGUAGE_CODES:
        if code.lower() == wanted:
            return code
    primary = wanted.split("-", 1)[0]
    for code in SUPPORTED_LANGUAGE_CODES:
        if code.lower().split("-", 1)[0] == primary:
            return code
    return None


def _field(payload: dict[str, object], *names: str) -> object | None:
    for name in names:
        if name in payload:
            return payload[name]
    return None


def parse_server_message(raw: str | bytes) -> list[StreamingTranscriptEvent]:
    """Extract transcript events from one server message; unknown messages yield nothing."""
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, dict):
        return []
    content = _field(payload, "serverContent", "server_content")
    if not isinstance(content, dict):
        return []
    events: list[StreamingTranscriptEvent] = []
    for kind, names in (
        ("interim", ("interimInputTranscription", "interim_input_transcription")),
        ("final", ("inputTranscription", "input_transcription")),
    ):
        part = _field(content, *names)
        text = part.get("text") if isinstance(part, dict) else None
        if isinstance(text, str) and text.strip():
            events.append(StreamingTranscriptEvent(kind=kind, text=text.strip()))  # type: ignore[arg-type]
    return events


class GeminiLiveSession:
    def __init__(self, connection: ClientConnection, end_grace_seconds: float) -> None:
        self._connection = connection
        self._end_grace_seconds = end_grace_seconds
        self._audio_ended = False
        self._end_requested = asyncio.Event()
        self._closed = False

    async def send_audio(self, pcm: bytes) -> None:
        message = {
            "realtimeInput": {
                "audio": {
                    "data": base64.b64encode(pcm).decode("ascii"),
                    "mimeType": AUDIO_MIME_TYPE,
                }
            }
        }
        await self._send(message)

    async def end_audio(self) -> None:
        if self._audio_ended:
            return
        self._audio_ended = True
        self._end_requested.set()
        await self._send({"realtimeInput": {"audioStreamEnd": True}})

    async def _send(self, message: dict[str, object]) -> None:
        try:
            await self._connection.send(json.dumps(message))
        except WebSocketException as error:
            _log_transport_failure("send", error)
            raise StreamingProviderError("Gemini connection failed") from None

    async def events(self) -> AsyncIterator[StreamingTranscriptEvent]:
        # After end_audio, wait only a short grace period for the last transcript.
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
                raise StreamingProviderError("Gemini connection closed") from None
            except WebSocketException as error:
                _log_transport_failure("receive", error)
                raise StreamingProviderError("Gemini connection failed") from None
            for event in parse_server_message(raw):
                yield event

    async def close(self) -> None:
        self._closed = True
        try:
            await self._connection.close()
        except WebSocketException:
            pass


def _log_transport_failure(stage: str, error: Exception) -> None:
    """Log only the failure class and any numeric status/close code, never URL, key or reason."""
    code: object = "-"
    if isinstance(error, InvalidStatus):
        code = error.response.status_code
    elif isinstance(error, ConnectionClosed):
        received = error.rcvd
        code = received.code if received is not None else "-"
    logger.warning("Gemini Live %s failed: error=%s code=%s", stage, type(error).__name__, code)


class GeminiLiveRecognitionProvider:
    provider_name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str = DEFAULT_BASE_URL,
        connect_timeout_seconds: float = 10,
        end_grace_seconds: float = 3,
    ) -> None:
        self._api_key = api_key
        self._model = model.removeprefix("models/")
        self._base_url = base_url.rstrip("/")
        self._connect_timeout_seconds = connect_timeout_seconds
        self._end_grace_seconds = end_grace_seconds

    def supports_locale(self, locale: str | None) -> bool:
        return not locale or resolve_language_code(locale) is not None

    async def open_session(self, locale: str | None) -> GeminiLiveSession:
        code = resolve_language_code(locale)
        setup = {
            "setup": {
                "model": f"models/{self._model}",
                "generationConfig": {"responseModalities": ["TEXT"]},
                "inputAudioTranscription": {"languageCodes": [code] if code else []},
            }
        }
        url = f"{self._base_url}{_ENDPOINT}?key={quote(self._api_key, safe='')}"
        try:
            connection = await connect(
                url,
                open_timeout=self._connect_timeout_seconds,
                max_size=1_000_000,
                logger=_TRANSPORT_LOGGER,
            )
        except (WebSocketException, OSError, TimeoutError) as error:
            _log_transport_failure("connect", error)  # OSError/TimeoutError have no code
            raise StreamingProviderError("Could not connect to Gemini Live") from None
        try:
            await connection.send(json.dumps(setup))
        except WebSocketException as error:
            await connection.close()
            _log_transport_failure("setup", error)
            raise StreamingProviderError("Could not start Gemini Live session") from None
        return GeminiLiveSession(connection, self._end_grace_seconds)
