"""Provider-agnostic speech recognition (ASR) and synthesis (TTS) interfaces."""

from aura_api.providers.speech.asr import (
    SpeechRecognitionProvider,
    SpeechRecognitionRequest,
    SpeechRecognitionResult,
)
from aura_api.providers.speech.tts import (
    SpeechSynthesisProvider,
    SpeechSynthesisRequest,
    SpeechSynthesisResult,
)

__all__ = [
    "SpeechRecognitionProvider",
    "SpeechRecognitionRequest",
    "SpeechRecognitionResult",
    "SpeechSynthesisProvider",
    "SpeechSynthesisRequest",
    "SpeechSynthesisResult",
]
