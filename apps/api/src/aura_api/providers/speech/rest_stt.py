"""Sarvam and ElevenLabs batch (REST) speech-to-text for uploaded clips."""

from collections.abc import Collection

import httpx

from aura_api.providers.speech import elevenlabs_stt, sarvam_stt
from aura_api.providers.speech.asr import SpeechRecognitionRequest, SpeechRecognitionResult
from aura_api.providers.speech.capabilities import primary_language
from aura_api.providers.speech.http import SpeechHttpClient
from aura_api.providers.speech.openai import _EXTENSIONS, SpeechProviderError, _media_type

SARVAM_BASE_URL = "https://api.sarvam.ai"
ELEVENLABS_BASE_URL = "https://api.elevenlabs.io"
ELEVENLABS_STT_MODEL = "scribe_v2"


def _upload(request: SpeechRecognitionRequest) -> dict[str, tuple[str, bytes, str]]:
    media_type = _media_type(request.content_type)
    extension = _EXTENSIONS.get(media_type)
    if extension is None:
        raise SpeechProviderError("Unsupported audio type")
    return {"file": (f"audio.{extension}", request.audio, media_type)}


def _result(payload: object, field: str, locale: object) -> SpeechRecognitionResult:
    text = payload.get(field) if isinstance(payload, dict) else None
    if not isinstance(text, str):
        raise SpeechProviderError("The transcription response was malformed")
    return SpeechRecognitionResult(text=text.strip(), detected_locale=locale)


def _json(response: httpx.Response) -> dict:
    try:
        payload = response.json()
    except ValueError:
        raise SpeechProviderError("The transcription response was malformed") from None
    return payload if isinstance(payload, dict) else {}


class SarvamRecognitionProvider(SpeechHttpClient):
    """``POST /speech-to-text``. Intended by Sarvam for clips under 30 seconds."""

    provider_name = "sarvam"

    def __init__(
        self,
        api_key: str,
        model: str = sarvam_stt.DEFAULT_MODEL,
        mode: str = sarvam_stt.DEFAULT_MODE,
        base_url: str = SARVAM_BASE_URL,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
        allowed_models: Collection[str] = (),
    ) -> None:
        if mode not in sarvam_stt.ALLOWED_MODES:
            raise ValueError(f"mode must be one of {', '.join(sarvam_stt.ALLOWED_MODES)}")
        super().__init__(
            "Sarvam", {"api-subscription-key": api_key}, base_url, timeout_seconds, client
        )
        self._model = model
        self._mode = mode
        self._allowed_models = frozenset(m for m in allowed_models if m.startswith("saa"))

    def supports_locale(self, locale: str | None) -> bool:
        return sarvam_stt.resolve_language_code(locale) is not None

    async def transcribe(self, request: SpeechRecognitionRequest) -> SpeechRecognitionResult:
        code = sarvam_stt.resolve_language_code(request.locale)
        if code is None:
            raise SpeechProviderError("Unsupported language")
        response = await self._post(
            "/speech-to-text",
            data={
                "model": request.model if request.model in self._allowed_models else self._model,
                "mode": self._mode,
                "language_code": "unknown" if code == "auto" else code,
            },
            files=_upload(request),
        )
        payload = _json(response)
        detected = sarvam_stt._clean_locale(payload.get("language_code"))
        return _result(payload, "transcript", None if detected == "unknown" else detected)


class ElevenLabsRecognitionProvider(SpeechHttpClient):
    """``POST /v1/speech-to-text`` (Scribe)."""

    provider_name = "elevenlabs"

    def __init__(
        self,
        api_key: str,
        model: str = ELEVENLABS_STT_MODEL,
        base_url: str = ELEVENLABS_BASE_URL,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
        allowed_models: Collection[str] = (),
    ) -> None:
        super().__init__("ElevenLabs", {"xi-api-key": api_key}, base_url, timeout_seconds, client)
        self._model = model
        self._allowed_models = frozenset(m for m in allowed_models if m.startswith("scribe"))

    def supports_locale(self, locale: str | None) -> bool:
        return True

    async def transcribe(self, request: SpeechRecognitionRequest) -> SpeechRecognitionResult:
        data = {
            "model_id": request.model if request.model in self._allowed_models else self._model
        }
        language = primary_language(request.locale)
        if language:
            data["language_code"] = language
        response = await self._post("/v1/speech-to-text", data=data, files=_upload(request))
        payload = _json(response)
        detected = elevenlabs_stt._clean_language(payload.get("language_code"))
        return _result(payload, "text", detected)
