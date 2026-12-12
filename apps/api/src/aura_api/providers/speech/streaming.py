"""Provider-agnostic interfaces for continuous (streaming) speech recognition."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol


async def receive_unless_interrupted(
    receive: Callable[[], Awaitable[str | bytes]],
    interrupt: asyncio.Event,
    timeout: float | None,
) -> str | bytes | None:
    """Wait for one message, returning ``None`` if ``interrupt`` is set while waiting.

    Lets an adapter that is blocked without a timeout notice ``end_audio`` and start its grace
    window. Once ``interrupt`` is already set this is a plain ``receive`` with ``timeout``.
    Raises ``TimeoutError`` on timeout. ``receive`` must be safe to cancel (``websockets`` is).
    """
    if interrupt.is_set():
        return await asyncio.wait_for(receive(), timeout)
    receiving = asyncio.ensure_future(receive())
    interrupted = asyncio.ensure_future(interrupt.wait())
    try:
        await asyncio.wait(
            {receiving, interrupted}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        interrupted.cancel()
        receiving.cancel()  # no effect when a message already arrived
        await asyncio.gather(receiving, interrupted, return_exceptions=True)
    if not receiving.cancelled():
        return receiving.result()
    if interrupt.is_set():
        return None
    raise TimeoutError


@dataclass(frozen=True, slots=True)
class StreamingTranscriptEvent:
    """A recognition update. ``final`` events are complete utterances; ``interim`` are previews."""

    kind: Literal["interim", "final"]
    text: str
    detected_locale: str | None = None
    language_confidence: float | None = None


@dataclass(frozen=True, slots=True)
class StreamingProviderNotice:
    """Which recognizer is serving a session. Only the routing layer emits these.

    ``reason`` is ``selected`` (initial choice), ``fallback`` (switched after a failure with all
    buffered audio replayed) or ``fallback_partial`` (switched, but some audio was too old to
    replay, so a few words may be missing). ``previous`` names the provider that was replaced.
    """

    provider: str
    reason: Literal["selected", "fallback", "fallback_partial"]
    previous: str | None = None


class StreamingProviderError(RuntimeError):
    """Streaming failure. Messages never include credentials, URLs, audio or provider bodies."""


class StreamingRecognitionSession(Protocol):
    """One live recognition connection. Audio is PCM s16le, 16 kHz, mono."""

    async def send_audio(self, pcm: bytes) -> None:
        """Send a chunk of audio."""

    async def end_audio(self) -> None:
        """Signal that no more audio will be sent so pending text is finalized."""

    def events(self) -> AsyncIterator[StreamingTranscriptEvent | StreamingProviderNotice]:
        """Yield transcript events until the session ends.

        Plain providers yield only transcript events; a routing provider may also yield notices.
        """

    async def close(self) -> None:
        """Release the connection. Safe to call more than once."""


class StreamingSpeechRecognitionProvider(Protocol):
    """Interface implemented by streaming speech-to-text providers."""

    def supports_locale(self, locale: str | None) -> bool:
        """Return whether this provider can recognize ``locale`` (``None`` means auto-detect)."""

    async def open_session(self, locale: str | None) -> StreamingRecognitionSession:
        """Open a live session. Raises ``StreamingProviderError`` on failure."""
