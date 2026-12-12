"""ElevenLabs text-to-speech (REST) returning MP3."""

import re
from collections.abc import Collection

import httpx

from aura_api.providers.speech.capabilities import primary_language
from aura_api.providers.speech.http import SpeechHttpClient
from aura_api.providers.speech.openai import SpeechProviderError
from aura_api.providers.speech.tts import SpeechSynthesisRequest, SpeechSynthesisResult

DEFAULT_BASE_URL = "https://api.elevenlabs.io"
DEFAULT_MODEL = "eleven_multilingual_v2"
DEFAULT_VOICE_ID = "JBFqnCBsd6RMkjVDRZzb"
# Multilingual v2 and Flash do not cover these languages; v3 does.
EXTENDED_MODEL = "eleven_v3"
_NEEDS_EXTENDED = frozenset({"te", "kn", "ml"})
_COVERS_ALL = ("eleven_v3", "eleven_v4")
_VOICE_ID = re.compile(r"^[A-Za-z0-9]{16,40}$")


class ElevenLabsSynthesisProvider(SpeechHttpClient):
    provider_name = "elevenlabs"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        voice_id: str = DEFAULT_VOICE_ID,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
        allowed_models: Collection[str] = (),
    ) -> None:
        if not _VOICE_ID.match(voice_id):  # it becomes part of the URL path
            raise ValueError("AURA_SPEECH_ELEVENLABS_VOICE_ID is not a valid voice ID")
        super().__init__("ElevenLabs", {"xi-api-key": api_key}, base_url, timeout_seconds, client)
        self._model = model
        self._voice_id = voice_id
        self._allowed_models = frozenset(m for m in allowed_models if m.startswith("eleven"))

    def supports_locale(self, locale: str | None) -> bool:
        return True

    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        model = request.model if request.model in self._allowed_models else self._model
        if primary_language(request.locale) in _NEEDS_EXTENDED and not model.startswith(
            _COVERS_ALL
        ):
            model = EXTENDED_MODEL
        # Anything that is not a voice ID (for example another vendor's voice name) is ignored.
        voice = request.voice if request.voice and _VOICE_ID.match(request.voice) else None
        response = await self._post(
            f"/v1/text-to-speech/{voice or self._voice_id}",
            params={"output_format": "mp3_44100_128"},
            json={"text": request.text, "model_id": model},
        )
        if not response.content:
            raise SpeechProviderError("ElevenLabs returned empty audio")
        return SpeechSynthesisResult(audio=response.content, content_type="audio/mpeg")
