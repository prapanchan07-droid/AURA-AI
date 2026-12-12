from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class SpeechSynthesisRequest:
    """Text to synthesize."""

    text: str
    locale: str
    """BCP 47 language tag, e.g. ``en-US``."""
    voice: str | None = None
    """Optional provider-neutral voice identifier; ``None`` uses the provider default."""
    model: str | None = None
    """Requested model; adapters use it only if the server allows it, else their default."""
    provider: str | None = None
    """Preferred provider name; honored only when several are configured."""


@dataclass(frozen=True, slots=True)
class SpeechSynthesisResult:
    """Synthesized audio output."""

    audio: bytes
    content_type: str
    """MIME type of ``audio``, e.g. ``audio/mpeg``."""
    duration_seconds: float | None = None
    sample_rate_hz: int | None = None


class SpeechSynthesisProvider(Protocol):
    """Interface implemented by text-to-speech providers."""

    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        """Synthesize speech audio for the text in ``request``."""
