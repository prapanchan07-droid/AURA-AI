import logging
import math
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from aura_api.providers.speech import (
    SpeechRecognitionProvider,
    SpeechRecognitionRequest,
    SpeechSynthesisProvider,
    SpeechSynthesisRequest,
)
from aura_api.security import MAX_AUDIO_UPLOAD_BYTES


# Media types (parameters such as ";codecs=opus" ignored) accepted for transcription uploads.
# The video/* entries are audio-only containers that clients such as WhatsApp label as video.
ACCEPTED_TRANSCRIPTION_MEDIA_TYPES = frozenset(
    {
        "audio/webm",
        "audio/ogg",
        "audio/wav",
        "audio/wave",
        "audio/x-wav",
        "audio/vnd.wave",
        "audio/mpeg",
        "audio/mp3",
        "audio/mp4",
        "audio/x-m4a",
        "audio/m4a",
        "audio/flac",
        "audio/x-flac",
        "video/mp4",
        "video/webm",
    }
)

logger = logging.getLogger("aura_api.speech")

router = APIRouter(prefix="/api/v1/speech", tags=["speech"])


class SpeechTranscriptionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    detected_locale: str | None = Field(default=None, min_length=2, max_length=35)


class SpeechSynthesisBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=4000, pattern=r".*\S.*")
    locale: str = Field(min_length=2, max_length=35)
    voice: str | None = Field(default=None, min_length=1, max_length=100)
    # Optional preferences; anything the server has not configured falls back to its default.
    provider: str | None = Field(default=None, min_length=1, max_length=64)
    model: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("text")
    @classmethod
    def text_must_not_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("text must contain non-whitespace characters")
        return normalized


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detail: str


# Returned by the request guard on the chat and speech write routes.
GUARD_RESPONSES: dict[int | str, dict[str, Any]] = {
    403: {"model": ErrorResponse, "description": "The request's Origin is not allowed."},
    413: {"model": ErrorResponse, "description": "The request body is too large."},
    429: {"model": ErrorResponse, "description": "Too many requests; see Retry-After."},
}


class SpeechValidationErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detail: list[dict[str, Any]]


def get_speech_recognition_provider(request: Request) -> SpeechRecognitionProvider | None:
    """Return the configured ASR adapter, if one is available."""
    return request.app.state.speech_recognition_provider


def get_speech_synthesis_provider(request: Request) -> SpeechSynthesisProvider | None:
    """Return the configured TTS adapter, if one is available."""
    return request.app.state.speech_synthesis_provider


def _log_provider_failure(operation: str, error: Exception) -> None:
    """Log the failure class and, for adapter errors, the sanitized upstream status/request ID."""
    logger.warning(
        "Speech %s provider failed: error=%s status=%s request_id=%s",
        operation,
        type(error).__name__,
        getattr(error, "status_code", None) or "-",
        getattr(error, "request_id", None) or "-",
    )


@router.post(
    "/transcriptions",
    response_model=SpeechTranscriptionResponse,
    responses={
        **GUARD_RESPONSES,
        413: {"model": ErrorResponse, "description": "The audio upload exceeds 25 MiB."},
        415: {"model": ErrorResponse, "description": "The uploaded audio type is not supported."},
        422: {
            "model": SpeechValidationErrorResponse,
            "description": "The transcription request is invalid.",
        },
        502: {"model": ErrorResponse, "description": "The speech recognition provider failed."},
        503: {"model": ErrorResponse, "description": "No speech recognition provider is configured."},
    },
)
async def create_speech_transcription(
    audio: Annotated[UploadFile, File(description="Audio clip to transcribe.")],
    locale: Annotated[str | None, Form(min_length=2, max_length=35)] = None,
    preferred_provider: Annotated[
        str | None, Form(alias="provider", min_length=1, max_length=64)
    ] = None,
    model: Annotated[str | None, Form(min_length=1, max_length=100)] = None,
    provider: Annotated[
        SpeechRecognitionProvider | None, Depends(get_speech_recognition_provider)
    ] = None,
) -> SpeechTranscriptionResponse:
    """Transcribe an uploaded audio clip through the configured ASR adapter."""
    content_type = audio.content_type or "application/octet-stream"
    if content_type.split(";", 1)[0].strip().lower() not in ACCEPTED_TRANSCRIPTION_MEDIA_TYPES:
        await audio.close()
        raise HTTPException(status_code=415, detail="Unsupported audio content type")

    try:
        audio_bytes = await audio.read(MAX_AUDIO_UPLOAD_BYTES + 1)
    finally:
        await audio.close()

    if len(audio_bytes) > MAX_AUDIO_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Audio upload exceeds 25 MiB")
    if not audio_bytes:
        raise HTTPException(
            status_code=422,
            detail=[
                {
                    "loc": ["body", "audio"],
                    "msg": "Audio upload must not be empty",
                    "type": "value_error",
                }
            ],
        )
    if provider is None:
        raise HTTPException(status_code=503, detail="No speech recognition provider is configured")

    try:
        result = await provider.transcribe(
            SpeechRecognitionRequest(
                audio=audio_bytes,
                content_type=content_type,
                locale=locale,
                model=model,
                provider=preferred_provider,
            )
        )
        return SpeechTranscriptionResponse(
            text=result.text,
            detected_locale=result.detected_locale,
        )
    except HTTPException:
        raise
    except Exception as error:
        _log_provider_failure("recognition", error)
        raise HTTPException(status_code=502, detail="Speech recognition provider failed") from error


@router.post(
    "/syntheses",
    response_class=Response,
    responses={
        **GUARD_RESPONSES,
        200: {
            "description": "Synthesized audio bytes; metadata is returned in optional headers.",
            "content": {"audio/*": {"schema": {"type": "string", "format": "binary"}}},
            "headers": {
                "X-Audio-Duration-Seconds": {
                    "description": "Audio duration in seconds, when known.",
                    "schema": {"type": "number", "exclusiveMinimum": 0},
                },
                "X-Audio-Sample-Rate-Hz": {
                    "description": "Audio sample rate in hertz, when known.",
                    "schema": {"type": "integer", "minimum": 1},
                },
            },
        },
        422: {
            "model": SpeechValidationErrorResponse,
            "description": "The synthesis request is invalid.",
        },
        502: {"model": ErrorResponse, "description": "The speech synthesis provider failed."},
        503: {"model": ErrorResponse, "description": "No speech synthesis provider is configured."},
    },
)
async def create_speech_synthesis(
    body: SpeechSynthesisBody,
    provider: Annotated[
        SpeechSynthesisProvider | None, Depends(get_speech_synthesis_provider)
    ] = None,
) -> Response:
    """Synthesize speech through the configured TTS adapter and return raw audio."""
    if provider is None:
        raise HTTPException(status_code=503, detail="No speech synthesis provider is configured")

    try:
        result = await provider.synthesize(
            SpeechSynthesisRequest(
                text=body.text,
                locale=body.locale,
                voice=body.voice,
                model=body.model,
                provider=body.provider,
            )
        )
        if not isinstance(result.audio, bytes) or not result.audio:
            raise ValueError("The provider returned an empty or invalid audio payload")
        if not result.content_type.lower().startswith("audio/"):
            raise ValueError("The provider returned a non-audio content type")

        headers: dict[str, str] = {}
        if result.duration_seconds is not None:
            if not math.isfinite(result.duration_seconds) or result.duration_seconds <= 0:
                raise ValueError("The provider returned an invalid audio duration")
            headers["X-Audio-Duration-Seconds"] = format(result.duration_seconds, "g")
        if result.sample_rate_hz is not None:
            if result.sample_rate_hz <= 0:
                raise ValueError("The provider returned an invalid sample rate")
            headers["X-Audio-Sample-Rate-Hz"] = str(result.sample_rate_hz)

        return Response(content=result.audio, media_type=result.content_type, headers=headers)
    except HTTPException:
        raise
    except Exception as error:
        _log_provider_failure("synthesis", error)
        raise HTTPException(status_code=502, detail="Speech synthesis provider failed") from error
