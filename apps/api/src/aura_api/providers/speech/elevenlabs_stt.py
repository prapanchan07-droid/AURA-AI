"""ElevenLabs Scribe realtime streaming ASR adapter, behind the streaming speech protocol.

Follows ElevenLabs' realtime speech-to-text WebSocket reference
(``/v1/speech-to-text/realtime``). The API key is sent only in the ``xi-api-key`` header (never
in the URL or a token query parameter) and is never logged or included in an exception message.
Transcript text and audio are never logged either.

Documentation gaps (handled conservatively, not guessed): the maximum session length, keepalive
behaviour and recommended chunk size are not documented; ``language_code`` is documented only on
``committed_transcript_with_timestamps``, so timestamps are requested and the plain and the
timestamped committed events are paired into one final transcript.
"""

import asyncio
import base64
import json
import logging
import re
from collections import deque
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from aura_api.providers.speech.capabilities import TARGET_LANGUAGES, primary_language
from aura_api.providers.speech.streaming import (
    StreamingProviderError,
    StreamingTranscriptEvent,
    receive_unless_interrupted,
)

logger = logging.getLogger("aura_api.speech.elevenlabs")
_TRANSPORT_LOGGER = logging.getLogger("aura_api.speech.elevenlabs.transport")
_TRANSPORT_LOGGER.setLevel(logging.WARNING)

_KEY_HEADER = re.compile(r"(?i)(xi-api-key\S*:?\s*)\S+")


class _RedactApiKey(logging.Filter):
    """websockets logs request headers at DEBUG; make sure the key can never appear there."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _KEY_HEADER.sub(r"\g<1>REDACTED", record.getMessage())
        record.args = None
        return True


_TRANSPORT_LOGGER.addFilter(_RedactApiKey())

DEFAULT_BASE_URL = "wss://api.elevenlabs.io"
_PATH = "/v1/speech-to-text/realtime"
# `scribe_v2_realtime` is the API reference's documented default. `scribe_v3_live` is accepted
# by the endpoint per the reference, but its parameter compatibility is not yet verified here.
DEFAULT_MODEL = "scribe_v2_realtime"
ALLOWED_MODELS = ("scribe_v2_realtime", "scribe_v3_live")
ALLOWED_COMMIT_STRATEGIES = ("vad", "manual", "turn_prediction")
DEFAULT_COMMIT_STRATEGY = "vad"
SAMPLE_RATE = 16000
_SILENCE_100MS = b"\x00" * (SAMPLE_RATE // 10 * 2)

# Error events from the reference. These two are expected during normal use and do not end a
# session; every other error event is treated as fatal.
_NONFATAL_ERRORS = frozenset({"commit_throttled", "insufficient_audio_activity"})
_ERROR_TYPES = frozenset(
    {
        "error",
        "auth_error",
        "quota_exceeded",
        "commit_throttled",
        "unaccepted_terms",
        "rate_limited",
        "queue_overflow",
        "resource_exhausted",
        "session_time_limit_exceeded",
        "input_error",
        "invalid_request",
        "chunk_size_exceeded",
        "insufficient_audio_activity",
        "transcriber_error",
    }
)

_LOCALE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$")
_TYPE_PATTERN = re.compile(r"^[a-z_]{1,40}$")
# ElevenLabs documents ISO 639-1/639-3 codes; normalize the target languages to 2 letters so the
# rest of AURA sees the same shape regardless of provider.
_ISO3_TO_ISO1 = {"eng": "en", "tam": "ta", "tel": "te", "kan": "kn", "mal": "ml"}


def resolve_language(locale: str | None) -> tuple[bool, str | None]:
    """Return ``(supported, code)``. ``code`` is ``None`` for automatic detection."""
    primary = primary_language(locale)
    if primary is None:
        return True, None
    if primary in TARGET_LANGUAGES:
        return True, primary
    return False, None


def _clean_language(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 35 or not _LOCALE_PATTERN.match(value):
        return None
    lowered = value.lower()
    return _ISO3_TO_ISO1.get(lowered, value)


def _pair_key(text: str) -> str:
    """Identity used to match a plain committed transcript with its timestamped twin."""
    return " ".join(text.split())


def _log_transport_failure(stage: str, error: Exception) -> None:
    """Log only the failure class and any numeric status/close code."""
    code: object = "-"
    if isinstance(error, InvalidStatus):
        code = error.response.status_code
    elif isinstance(error, ConnectionClosed):
        code = error.rcvd.code if error.rcvd is not None else "-"
    logger.warning("ElevenLabs STT %s failed: error=%s code=%s", stage, type(error).__name__, code)


class ElevenLabsStreamingSession:
    def __init__(
        self,
        connection: ClientConnection,
        model: str,
        end_grace_seconds: float,
        pair_wait_seconds: float,
    ) -> None:
        self._connection = connection
        self._model = model
        self._end_grace_seconds = end_grace_seconds
        self._pair_wait_seconds = pair_wait_seconds
        self._audio_ended = False
        self._end_requested = asyncio.Event()
        self._closed = False

    async def send_audio(self, pcm: bytes) -> None:
        await self._send_chunk(pcm, commit=False)

    async def end_audio(self) -> None:
        if self._audio_ended:
            return
        self._audio_ended = True
        self._end_requested.set()
        # Commit is a flag on an audio chunk (there is no separate message); a short silent
        # chunk carries it so pending speech is finalized without inventing audio content.
        await self._send_chunk(_SILENCE_100MS, commit=True)

    async def _send_chunk(self, pcm: bytes, commit: bool) -> None:
        message = {
            "message_type": "input_audio_chunk",
            "audio_base_64": base64.b64encode(pcm).decode("ascii"),
            "commit": commit,
            "sample_rate": SAMPLE_RATE,
        }
        try:
            await self._connection.send(json.dumps(message))
        except WebSocketException as error:
            _log_transport_failure("send", error)
            raise StreamingProviderError("ElevenLabs connection failed") from None

    async def events(self) -> AsyncIterator[StreamingTranscriptEvent]:
        loop = asyncio.get_running_loop()
        end_deadline: float | None = None
        pending: str | None = None  # plain committed text waiting for its timestamped twin
        pending_since = 0.0
        # Every commit arrives twice (plain and timestamped) but must become one final. These
        # hold the finals already emitted from one copy, oldest first, so the other copy is
        # dropped however late it arrives.
        owed_timestamped: deque[str] = deque(maxlen=8)
        owed_plain: deque[str] = deque(maxlen=8)

        def release_pending() -> StreamingTranscriptEvent:
            nonlocal pending
            assert pending is not None
            done, pending = pending, None
            owed_timestamped.append(_pair_key(done))
            return StreamingTranscriptEvent("final", done)

        while True:
            timeouts: list[float] = []
            if self._audio_ended:
                if end_deadline is None:
                    end_deadline = loop.time() + self._end_grace_seconds
                timeouts.append(max(end_deadline - loop.time(), 0))
            if pending is not None:
                timeouts.append(max(pending_since + self._pair_wait_seconds - loop.time(), 0))
            try:
                raw = await receive_unless_interrupted(
                    self._connection.recv, self._end_requested, min(timeouts, default=None)
                )
                if raw is None:  # end_audio arrived: start the grace window
                    continue
            except TimeoutError:
                if pending is not None:
                    yield release_pending()
                    continue
                return
            except ConnectionClosed as error:
                if pending is not None:
                    yield release_pending()
                if self._audio_ended or self._closed:
                    return
                _log_transport_failure("receive", error)
                raise StreamingProviderError("ElevenLabs connection closed") from None
            except WebSocketException as error:
                _log_transport_failure("receive", error)
                raise StreamingProviderError("ElevenLabs connection failed") from None

            try:
                message = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(message, dict):
                continue
            kind = message.get("message_type")
            if not isinstance(kind, str):
                continue

            if kind in _ERROR_TYPES:
                safe = kind if _TYPE_PATTERN.match(kind) else "unknown"
                fatal = kind not in _NONFATAL_ERRORS
                # The model id is configuration, not a secret; it makes model-specific
                # failures (for example an unsupported parameter) identifiable in logs.
                logger.warning(
                    "ElevenLabs STT reported an error: type=%s fatal=%s model=%s",
                    safe,
                    fatal,
                    self._model,
                )
                if fatal:
                    if pending is not None:
                        yield release_pending()
                    raise StreamingProviderError("ElevenLabs reported an error")
                continue

            text = message.get("text")
            if not isinstance(text, str):
                continue
            text = text.strip()

            if kind == "partial_transcript":
                if pending is not None:  # a new utterance began before the twin arrived
                    yield release_pending()
                if text:
                    yield StreamingTranscriptEvent("interim", text)
            elif kind == "committed_transcript":
                if not text:
                    continue
                key = _pair_key(text)
                if key in owed_plain:  # already emitted from the timestamped copy
                    owed_plain.remove(key)
                    continue
                if pending is not None:
                    yield release_pending()
                pending, pending_since = text, loop.time()
            elif kind == "committed_transcript_with_timestamps":
                if not text:
                    continue
                key = _pair_key(text)
                # Oldest first: a late copy of an emitted final is not the pending utterance's.
                if key in owed_timestamped:
                    owed_timestamped.remove(key)
                    continue
                if pending is not None and _pair_key(pending) == key:
                    pending = None
                else:
                    if pending is not None:
                        yield release_pending()
                    owed_plain.append(key)
                yield StreamingTranscriptEvent(
                    "final", text, detected_locale=_clean_language(message.get("language_code"))
                )

    async def close(self) -> None:
        self._closed = True
        try:
            await self._connection.close()
        except WebSocketException:
            pass


class ElevenLabsStreamingRecognitionProvider:
    provider_name = "elevenlabs"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        commit_strategy: str = DEFAULT_COMMIT_STRATEGY,
        connect_timeout_seconds: float = 10,
        end_grace_seconds: float = 3,
        pair_wait_seconds: float = 0.4,
    ) -> None:
        if model not in ALLOWED_MODELS:
            raise ValueError(f"model must be one of {', '.join(ALLOWED_MODELS)}")
        if commit_strategy not in ALLOWED_COMMIT_STRATEGIES:
            raise ValueError(f"commit_strategy must be one of {', '.join(ALLOWED_COMMIT_STRATEGIES)}")
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._commit_strategy = commit_strategy
        self._connect_timeout_seconds = connect_timeout_seconds
        self._end_grace_seconds = end_grace_seconds
        self._pair_wait_seconds = pair_wait_seconds

    def supports_locale(self, locale: str | None) -> bool:
        return resolve_language(locale)[0]

    async def open_session(self, locale: str | None) -> ElevenLabsStreamingSession:
        supported, code = resolve_language(locale)
        if not supported:
            raise StreamingProviderError("Unsupported language")
        params: dict[str, Any] = {
            "model_id": self._model,
            "audio_format": "pcm_16000",
            "commit_strategy": self._commit_strategy,
            "include_timestamps": "true",
            "include_language_detection": "true",
        }
        if code is not None:
            params["language_code"] = code
        try:
            connection = await connect(
                f"{self._base_url}{_PATH}?{urlencode(params)}",
                additional_headers={"xi-api-key": self._api_key},
                open_timeout=self._connect_timeout_seconds,
                max_size=1_000_000,
                logger=_TRANSPORT_LOGGER,
            )
        except (WebSocketException, OSError, TimeoutError) as error:
            _log_transport_failure("connect", error)
            raise StreamingProviderError("Could not connect to ElevenLabs") from None
        return ElevenLabsStreamingSession(
            connection, self._model, self._end_grace_seconds, self._pair_wait_seconds
        )
