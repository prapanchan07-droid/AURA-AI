from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class SpeechRecognitionRequest:
    """Audio to transcribe."""

    audio: bytes
    content_type: str
    """MIME type of ``audio``, e.g. ``audio/wav`` or ``audio/webm;codecs=opus``."""
    locale: str | None = None
    """Optional BCP 47 language tag hint, e.g. ``en-US``. ``None`` lets the provider detect."""
    model: str | None = None
    """Requested model; adapters use it only if the server allows it, else their default."""
    provider: str | None = None
    """Preferred provider name; honored only when several are configured."""


@dataclass(frozen=True, slots=True)
class SpeechRecognitionResult:
    """Transcription output."""

    text: str
    detected_locale: str | None = None
    """BCP 47 language tag detected by the provider, if available."""


class SpeechRecognitionProvider(Protocol):
    """Interface implemented by speech-to-text providers."""

    async def transcribe(self, request: SpeechRecognitionRequest) -> SpeechRecognitionResult:
        """Transcribe the audio in ``request`` to text."""
