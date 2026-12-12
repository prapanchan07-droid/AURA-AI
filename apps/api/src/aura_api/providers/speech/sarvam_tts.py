"""Sarvam Bulbul text-to-speech (REST) returning MP3."""

import base64
import binascii
import re
from collections.abc import Collection

import httpx

from aura_api.providers.speech.capabilities import primary_language
from aura_api.providers.speech.http import SpeechHttpClient
from aura_api.providers.speech.openai import SpeechProviderError
from aura_api.providers.speech.tts import SpeechSynthesisRequest, SpeechSynthesisResult

DEFAULT_BASE_URL = "https://api.sarvam.ai"
DEFAULT_MODEL = "bulbul:v2"
# Sarvam's current docs no longer list v2, so a rejected default is retried on this model.
FALLBACK_MODEL = "bulbul:v3"
LANGUAGE_CODES = {
    "ta": "ta-IN", "te": "te-IN", "kn": "kn-IN", "ml": "ml-IN", "hi": "hi-IN", "en": "en-IN",
}
_REJECTED = (400, 404, 422)
_SPEAKER = re.compile(r"^[a-z][a-z_]{1,39}$")
_SENTENCE_END = re.compile(r"(?<=[.!?।\n])\s+")


def split_text(text: str, limit: int) -> list[str]:
    """Split at sentence ends, then spaces, so each piece fits one request."""
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(text):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if current:
                pieces.append(current)
                current = ""
            pieces.append(sentence[:cut])
            sentence = sentence[cut:].lstrip()
        if current and len(current) + 1 + len(sentence) > limit:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


class SarvamSynthesisProvider(SpeechHttpClient):
    provider_name = "sarvam"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
        allowed_models: Collection[str] = (),
    ) -> None:
        super().__init__(
            "Sarvam", {"api-subscription-key": api_key}, base_url, timeout_seconds, client
        )
        self._model = model
        self._allowed_models = frozenset(m for m in allowed_models if m.startswith("bulbul"))

    def supports_locale(self, locale: str | None) -> bool:
        return primary_language(locale) in LANGUAGE_CODES

    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        language = LANGUAGE_CODES.get(primary_language(request.locale) or "")
        if language is None:
            raise SpeechProviderError("Unsupported language")
        models = [self._model]
        if request.model in self._allowed_models and request.model != self._model:
            models.insert(0, request.model)
        if self._model == DEFAULT_MODEL:
            models.append(FALLBACK_MODEL)
        # A voice name is provider-specific, so it is used only when Sarvam was asked for.
        voice = request.voice if request.provider == self.provider_name else None
        for position, model in enumerate(models):
            try:
                audio = await self._speak(request.text, language, model, voice)
                return SpeechSynthesisResult(audio=audio, content_type="audio/mpeg")
            except SpeechProviderError as error:
                if error.status_code not in _REJECTED or position == len(models) - 1:
                    raise
        raise SpeechProviderError("Sarvam synthesis failed")  # unreachable; satisfies typing

    async def _speak(self, text: str, language: str, model: str, voice: str | None) -> bytes:
        clips: list[bytes] = []
        for piece in split_text(text, 1500 if model == DEFAULT_MODEL else 2500):
            payload = {
                "text": piece,
                "language_code": language,
                "model": model,
                "output_audio_codec": "mp3",
            }
            if voice and _SPEAKER.match(voice):
                payload["speaker"] = voice
            response = await self._post("/text-to-speech", json=payload)
            try:
                clip = base64.b64decode("".join(response.json()["audios"]), validate=True)
            except (ValueError, KeyError, TypeError, binascii.Error):
                raise SpeechProviderError("Sarvam synthesis response was malformed") from None
            if not clip:
                raise SpeechProviderError("Sarvam returned empty audio")
            clips.append(clip)
        return b"".join(clips)  # MP3 is a frame stream, so clips concatenate
