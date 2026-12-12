"""WebSocket route for continuous speech recognition (see contracts/voice-session.md)."""

import asyncio
import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, WebSocket

from aura_api.providers.speech.router import AsrRouter
from aura_api.providers.speech.streaming import (
    StreamingProviderError,
    StreamingProviderNotice,
    StreamingRecognitionSession,
    StreamingSpeechRecognitionProvider,
)

logger = logging.getLogger("aura_api.speech_session")

router = APIRouter()

DEFAULT_MAX_SESSION_SECONDS = 540
MAX_FRAME_BYTES = 65_536
MAX_TEXT_CHARS = 4_096  # control messages are tiny
BYTES_PER_SECOND = 32_000  # 16 kHz * 2 bytes, mono
BUFFERED_AUDIO_ALLOWANCE_SECONDS = 15  # client may flush its reconnect buffer in one burst
START_TIMEOUT_SECONDS = 10
FINISH_TIMEOUT_SECONDS = 8
# Kept short: the client does not yet know it must buffer audio for the next session.
EXPIRY_FLUSH_SECONDS = 2

_GENERIC_MESSAGES = {
    "provider_unavailable": "Streaming speech recognition is not configured.",
    "unsupported_locale": "This language is not supported for streaming recognition.",
    "provider_failed": "Speech recognition failed.",
    "session_expired": "The session reached its maximum length.",
    "invalid_message": "The message was not valid.",
    "audio_too_large": "The audio exceeded the allowed size.",
}
_RETRYABLE = {"provider_failed", "session_expired"}


async def _send(websocket: WebSocket, payload: dict[str, Any]) -> bool:
    """Send JSON; return False (instead of raising) when the client is already gone."""
    try:
        await websocket.send_json(payload)
    except Exception:
        return False
    return True


async def _send_error_and_close(websocket: WebSocket, code: str) -> None:
    await _send(
        websocket,
        {
            "type": "error",
            "code": code,
            "message": _GENERIC_MESSAGES[code],
            "retryable": code in _RETRYABLE,
        },
    )
    reason = "session_expired" if code == "session_expired" else "error"
    await _send(websocket, {"type": "closed", "reason": reason})
    await _close_socket(websocket)


async def _close_socket(websocket: WebSocket) -> None:
    try:
        await websocket.close(code=1000)
    except Exception:
        pass


def _parse_json_object(raw: str | None) -> dict[str, Any] | None:
    if raw is not None and len(raw) > MAX_TEXT_CHARS:
        return None
    try:
        payload = json.loads(raw) if raw is not None else None
    except (ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


async def _await_start(websocket: WebSocket) -> tuple[bool, str | None, str | None]:
    """Return (ok, locale, preferred provider). On failure the client was already told why."""
    try:
        message = await asyncio.wait_for(websocket.receive(), START_TIMEOUT_SECONDS)
    except TimeoutError:
        await _send_error_and_close(websocket, "invalid_message")
        return False, None, None
    if message["type"] == "websocket.disconnect":
        return False, None, None
    payload = _parse_json_object(message.get("text"))
    locale = payload.get("locale") if payload else None
    valid_locale = locale is None or (isinstance(locale, str) and 2 <= len(locale.strip()) <= 35)
    if payload is None or payload.get("type") != "start" or not valid_locale:
        await _send_error_and_close(websocket, "invalid_message")
        return False, None, None
    preferred = payload.get("provider")  # optional preference; anything unusable is ignored
    return (
        True,
        locale.strip() if isinstance(locale, str) else None,
        preferred.strip().lower() if isinstance(preferred, str) else None,
    )


@router.websocket("/api/v1/speech/sessions")
async def speech_session(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    allowed = getattr(websocket.app.state, "allowed_web_origins", ())
    if origin is not None and origin not in allowed:
        await websocket.close(code=1008)
        return
    await websocket.accept()

    ok, locale, preferred = await _await_start(websocket)
    if not ok:
        return

    provider: StreamingSpeechRecognitionProvider | None = getattr(
        websocket.app.state, "streaming_recognition_provider", None
    )
    if provider is None:
        await _send_error_and_close(websocket, "provider_unavailable")
        return
    if not provider.supports_locale(locale):
        await _send_error_and_close(websocket, "unsupported_locale")
        return

    max_seconds = float(
        getattr(websocket.app.state, "speech_stream_max_seconds", DEFAULT_MAX_SESSION_SECONDS)
    )
    session_id = uuid.uuid4().hex
    try:
        if preferred and isinstance(provider, AsrRouter):
            session = await provider.open_session(locale, preferred=preferred)
        else:
            session = await provider.open_session(locale)
    except Exception as error:
        logger.warning(
            "Speech session %s failed to open: error=%s", session_id, type(error).__name__
        )
        await _send_error_and_close(websocket, "provider_failed")
        return

    ready = {"type": "ready", "session_id": session_id, "max_session_seconds": max_seconds}
    if not await _send(websocket, ready):
        await session.close()
        return
    logger.info("Speech session %s started", session_id)
    outcome = await _run_session(websocket, session, session_id, max_seconds)
    logger.info("Speech session %s ended: outcome=%s", session_id, outcome)


async def _run_session(
    websocket: WebSocket,
    session: StreamingRecognitionSession,
    session_id: str,
    max_seconds: float,
) -> str:
    audio_limit = (max_seconds + BUFFERED_AUDIO_ALLOWANCE_SECONDS) * BYTES_PER_SECOND
    audio_bytes = 0

    async def read_client() -> str:
        nonlocal audio_bytes
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return "client_gone"
            data = message.get("bytes")
            if data is not None:
                if len(data) > MAX_FRAME_BYTES:
                    return "audio_too_large"
                if not data or len(data) % 2:
                    return "invalid_message"
                audio_bytes += len(data)
                if audio_bytes > audio_limit:
                    return "audio_too_large"
                await session.send_audio(data)
                continue
            payload = _parse_json_object(message.get("text"))
            if payload is not None and payload.get("type") == "stop":
                await session.end_audio()
                return "client_stop"
            return "invalid_message"

    async def relay_events() -> None:
        current_id: str | None = None
        async for event in session.events():
            if isinstance(event, StreamingProviderNotice):
                # Which recognizer serves this session (and why it changed). Not a transcript.
                await _send(
                    websocket,
                    {
                        "type": "provider",
                        "provider": event.provider,
                        "reason": event.reason,
                        "previous": event.previous,
                    },
                )
                continue
            text = event.text.strip()
            if not text:
                continue
            if current_id is None:
                current_id = uuid.uuid4().hex
            if event.kind == "interim":
                await _send(
                    websocket,
                    {
                        "type": "interim",
                        "utterance_id": current_id,
                        "text": text,
                        "detected_locale": event.detected_locale,
                    },
                )
            else:
                await _send(
                    websocket,
                    {
                        "type": "final",
                        "utterance_id": current_id,
                        "text": text,
                        "detected_locale": event.detected_locale,
                        "language_confidence": event.language_confidence,
                    },
                )
                current_id = None

    reader = asyncio.create_task(read_client())
    relay = asyncio.create_task(relay_events())
    expiry = asyncio.create_task(asyncio.sleep(max_seconds))
    tasks = {reader, relay, expiry}
    outcome = "error"
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        if reader.done() and not reader.cancelled() and reader.exception() is None:
            result = reader.result()
            if result == "client_gone":
                return "client_gone"
            if result == "client_stop":
                outcome = await _finish_after_stop(websocket, relay)
                return outcome
            await _send_error_and_close(websocket, result)
            return result
        if expiry.done():
            await _flush_on_expiry(session, reader, relay)
            await _send_error_and_close(websocket, "session_expired")
            return "session_expired"
        # The provider failed or ended unexpectedly, or reading client/provider raised.
        failure = relay.exception() if relay.done() and not relay.cancelled() else None
        failure = failure or (reader.exception() if reader.done() else None)
        if failure is not None and not isinstance(failure, StreamingProviderError):
            logger.warning("Speech session %s failed: error=%s", session_id, type(failure).__name__)
        await _send_error_and_close(websocket, "provider_failed")
        return "provider_failed"
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await session.close()
        await _close_socket(websocket)


async def _flush_on_expiry(
    session: StreamingRecognitionSession,
    reader: asyncio.Task[str],
    relay: asyncio.Task[None],
) -> None:
    """Best effort: stop taking audio and deliver any pending final before expiring."""
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)
    if relay.done():
        return
    try:
        async with asyncio.timeout(EXPIRY_FLUSH_SECONDS):
            await session.end_audio()
            await asyncio.shield(relay)
    except Exception:  # includes the timeout; the session expires either way
        pass


async def _finish_after_stop(websocket: WebSocket, relay: asyncio.Task[None]) -> str:
    """After `stop`, let the provider flush pending text, then close cleanly."""
    try:
        await asyncio.wait_for(asyncio.shield(relay), FINISH_TIMEOUT_SECONDS)
    except TimeoutError:
        pass
    except Exception:
        await _send_error_and_close(websocket, "provider_failed")
        return "provider_failed"
    await _send(websocket, {"type": "closed", "reason": "client_stop"})
    return "client_stop"
