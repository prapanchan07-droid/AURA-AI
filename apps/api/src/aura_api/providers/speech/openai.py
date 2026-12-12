"""OpenAI ASR/TTS adapters behind the provider-neutral speech protocols."""

import logging
import re
from collections.abc import Collection

import httpx

from aura_api.providers.speech.asr import SpeechRecognitionRequest, SpeechRecognitionResult
from aura_api.providers.speech.tts import SpeechSynthesisRequest, SpeechSynthesisResult

logger = logging.getLogger("aura_api.speech.openai")

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_TTS_VOICE = "alloy"

_EXTENSIONS = {
    "audio/webm": "webm",
    "video/webm": "webm",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/wave": "wav",
    "audio/x-wav": "wav",
    "audio/vnd.wave": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "mp4",
    "video/mp4": "mp4",
    "audio/x-m4a": "m4a",
    "audio/m4a": "m4a",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
}
_LANGUAGE_PATTERN = re.compile(r"^[A-Za-z]{2}(?:[-_]|$)")
_UNSAFE_REQUEST_ID_CHARS = re.compile(r"[^A-Za-z0-9._-]")


def _uses_languages_array(model: str) -> bool:
    """gpt-transcribe takes `languages` (array) and rejects the singular `language` field."""
    return model.lower().startswith("gpt-transcribe")


def _detected_locale(payload: dict[str, object]) -> str | None:
    """Return the first detected language code (reported by gpt-transcribe), if any."""
    languages = payload.get("languages")
    if isinstance(languages, list) and languages and isinstance(languages[0], dict):
        code = languages[0].get("code")
        if isinstance(code, str) and 2 <= len(code) <= 35:
            return code
    return None


class SpeechProviderError(RuntimeError):
    """Upstream speech failure. Messages never include credentials or response bodies."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        request_id: str | None = None,
        transient: bool = False,
    ) -> None:
        super().__init__(message)
        self.transient = transient
        self.status_code = status_code
        self.request_id = request_id


def _safe_request_id(value: str | None) -> str | None:
    """Return the upstream request ID reduced to a short, log-safe token."""
    if not value:
        return None
    return _UNSAFE_REQUEST_ID_CHARS.sub("", value)[:100] or None


def _media_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def _language_hint(locale: str | None) -> str | None:
    """Reduce a BCP 47 tag to the ISO-639-1 code OpenAI accepts; skip tags we can't reduce."""
    if locale and _LANGUAGE_PATTERN.match(locale):
        return locale[:2].lower()
    return None


class _OpenAIClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        timeout_seconds: float,
        client: httpx.AsyncClient | None,
    ) -> None:
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _post(self, path: str, **kwargs: object) -> httpx.Response:
        try:
            response = await self._client.post(
                f"{self._base_url}{path}", headers=self._headers, **kwargs
            )
        except httpx.HTTPError as error:
            logger.warning(
                "OpenAI speech request failed: path=%s error=%s", path, type(error).__name__
            )
            raise SpeechProviderError(
                f"OpenAI request failed ({type(error).__name__})", transient=True
            ) from None
        if response.status_code >= 400:
            # Only the status and request ID are logged; never the body, headers, or payload.
            request_id = _safe_request_id(response.headers.get("x-request-id"))
            logger.warning(
                "OpenAI speech request rejected: path=%s status=%d request_id=%s",
                path,
                response.status_code,
                request_id or "-",
            )
            raise SpeechProviderError(
                f"OpenAI returned HTTP {response.status_code}",
                status_code=response.status_code,
                request_id=request_id,
            )
        return response


class OpenAISpeechRecognitionProvider(_OpenAIClient):
    """Speech-to-text via POST /audio/transcriptions (response_format=json)."""

    provider_name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 60,
        client: httpx.AsyncClient | None = None,
        allowed_models: Collection[str] = (),
    ) -> None:
        super().__init__(api_key, base_url, timeout_seconds, client)
        self._model = model
        self._allowed_models = frozenset(allowed_models)

    async def transcribe(self, request: SpeechRecognitionRequest) -> SpeechRecognitionResult:
        if request.model in self._allowed_models and request.model != self._model:
            try:
                return await self._transcribe(request, request.model)
            except SpeechProviderError:
                logger.warning("Requested ASR model failed; using the server default")
        return await self._transcribe(request, self._model)

    async def _transcribe(
        self, request: SpeechRecognitionRequest, model: str
    ) -> SpeechRecognitionResult:
        media_type = _media_type(request.content_type)
        extension = _EXTENSIONS.get(media_type)
        if extension is None:
            raise SpeechProviderError(f"Unsupported audio type: {media_type}")
        data: dict[str, str | list[str]] = {"model": model, "response_format": "json"}
        language = _language_hint(request.locale)
        if language:
            if _uses_languages_array(model):
                data["languages[]"] = [language]
            else:
                data["language"] = language
        response = await self._post(
            "/audio/transcriptions",
            data=data,
            files={"file": (f"audio.{extension}", request.audio, media_type)},
        )
        try:
            payload = response.json()
            text = payload["text"]
        except (ValueError, KeyError, TypeError):
            raise SpeechProviderError("OpenAI transcription response was malformed") from None
        if not isinstance(text, str):
            raise SpeechProviderError("OpenAI transcription response was malformed")
        return SpeechRecognitionResult(text=text.strip(), detected_locale=_detected_locale(payload))


class OpenAISpeechSynthesisProvider(_OpenAIClient):
    """Text-to-speech via POST /audio/speech (MP3 output)."""

    provider_name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str,
        default_voice: str = DEFAULT_TTS_VOICE,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 60,
        client: httpx.AsyncClient | None = None,
        allowed_models: Collection[str] = (),
    ) -> None:
        super().__init__(api_key, base_url, timeout_seconds, client)
        self._model = model
        self._default_voice = default_voice
        self._allowed_models = frozenset(allowed_models)

    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        if request.model in self._allowed_models and request.model != self._model:
            try:
                return await self._synthesize(request, request.model)
            except SpeechProviderError:
                logger.warning("Requested TTS model failed; using the server default")
        return await self._synthesize(request, self._model)

    async def _synthesize(
        self, request: SpeechSynthesisRequest, model: str
    ) -> SpeechSynthesisResult:
        # OpenAI TTS infers language from the text; request.locale is not sent.
        response = await self._post(
            "/audio/speech",
            json={
                "model": model,
                "input": request.text,
                "voice": request.voice or self._default_voice,
                "response_format": "mp3",
            },
        )
        if not response.content:
            raise SpeechProviderError("OpenAI returned empty audio")
        return SpeechSynthesisResult(audio=response.content, content_type="audio/mpeg")
