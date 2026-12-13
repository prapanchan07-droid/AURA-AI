import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from aura_api.auth import SupabaseAuth, current_user_id, read_auth_config
from aura_api.conversations import (
    ConversationNotFound,
    ConversationRepository,
    InMemoryConversationRepository,
    MessageRole,
)
from aura_api.postgres import PostgresConversationRepository
from aura_api.providers.chat import (
    ChatProvider,
    ChatProviderError,
    ChatTurn,
    EchoChatProvider,
    build_barge_in_block,
)
from aura_api.providers.chat_completions import OpenAICompatibleChatProvider
from aura_api.providers.chat_router import ChatHealth, ChatRouter
from aura_api.providers.claude_chat import DEFAULT_BASE_URL as CLAUDE_DEFAULT_BASE_URL
from aura_api.providers.claude_chat import DEFAULT_MAX_TOKENS as CLAUDE_DEFAULT_MAX_TOKENS
from aura_api.providers.claude_chat import DEFAULT_MODEL as CLAUDE_DEFAULT_MODEL
from aura_api.providers.claude_chat import ClaudeChatProvider
from aura_api.providers.gemini_chat import DEFAULT_MAX_OUTPUT_TOKENS as GEMINI_DEFAULT_MAX_TOKENS
from aura_api.providers.gemini_chat import DEFAULT_MODEL as GEMINI_DEFAULT_MODEL
from aura_api.providers.gemini_chat import GeminiChatProvider
from aura_api.providers.sarvam_chat import (
    DEFAULT_BASE_URL as SARVAM_DEFAULT_BASE_URL,
)
from aura_api.providers.sarvam_chat import (
    DEFAULT_MAX_TOKENS as SARVAM_DEFAULT_MAX_TOKENS,
)
from aura_api.providers.sarvam_chat import (
    DEFAULT_MODEL as SARVAM_DEFAULT_MODEL,
)
from aura_api.providers.profile import build_profile_block, update_profile
from aura_api.providers.sarvam_chat import SarvamChatProvider
from aura_api.providers.search import SearchSession, SerperClient
from aura_api.providers.speech import SpeechRecognitionProvider, SpeechSynthesisProvider
from aura_api.providers.speech.factory import (
    build_recognition_provider,
    build_streaming_provider,
    build_synthesis_provider,
)
from aura_api.providers.speech.streaming import StreamingSpeechRecognitionProvider
from aura_api.providers.speech.openai import (
    DEFAULT_BASE_URL as OPENAI_DEFAULT_BASE_URL,
)
from aura_api.providers.speech.openai import (
    DEFAULT_TTS_VOICE,
    OpenAISpeechRecognitionProvider,
    OpenAISpeechSynthesisProvider,
)
from aura_api.security import (
    RequestGuardMiddleware,
    RequestLimiter,
    SafeErrorMiddleware,
    allowed_web_origins,
    search_limiter_from_env,
    search_quota_key,
    silence_websocket_frame_logs,
    take_search_slot,
    web_search_permitted,
)
from aura_api.speech import GUARD_RESPONSES, ErrorResponse
from aura_api.speech import router as speech_router
from aura_api.speech_session import DEFAULT_MAX_SESSION_SECONDS
from aura_api.speech_session import router as speech_session_router

ALLOWED_WEB_ORIGINS = allowed_web_origins()  # AURA_ALLOWED_WEB_ORIGINS, else localhost
API_VERSION = "0.4.0"

logger = logging.getLogger("aura_api.main")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    database_url = os.getenv("AURA_DATABASE_URL")
    if database_url:
        repository: ConversationRepository = await PostgresConversationRepository.connect(
            database_url
        )
    else:
        repository = InMemoryConversationRepository()
    try:
        auth_config = read_auth_config()
        provider = create_chat_provider()
    except Exception:
        close_repository = getattr(repository, "close", None)
        if close_repository is not None:
            await close_repository()
        raise
    app.state.conversation_repository = repository
    auth = SupabaseAuth(auth_config) if auth_config else None
    app.state.auth = auth
    app.state.user_profile_enabled = read_profile_enabled()
    if auth is None:
        logging.getLogger("aura_api.auth").warning(
            "Authentication is off: anyone who can reach the API can use it"
        )
    app.state.chat_provider = provider
    app.state.request_limiter = RequestLimiter.from_env()
    alternatives = create_chat_alternatives(provider)
    app.state.chat_alternatives = alternatives
    app.state.chat_health = ChatHealth()
    app.state.chat_allowed_models = read_chat_allowed_models()
    web_search = SerperClient.from_env()
    app.state.web_search = web_search
    app.state.search_limiter = search_limiter_from_env()
    speech_recognition = create_speech_recognition_provider()
    speech_synthesis = create_speech_synthesis_provider()
    app.state.speech_recognition_provider = speech_recognition
    app.state.speech_synthesis_provider = speech_synthesis
    app.state.streaming_recognition_provider = create_streaming_recognition_provider()
    app.state.speech_stream_max_seconds = read_stream_max_seconds()
    if getattr(provider, "provider_name", "") == "echo":
        logger.warning(
            "Chat is using the echo placeholder, which repeats input and is NOT an AI model. "
            "Set SARVAM_API_KEY (or the AURA_LLM_* settings) for real replies."
        )
    try:
        yield
    finally:
        for speech_provider in (speech_recognition, speech_synthesis):
            close_speech = getattr(speech_provider, "close", None)
            if close_speech is not None:
                await close_speech()
        for chat_provider in (provider, *alternatives.values()):
            close_provider = getattr(chat_provider, "close", None)
            if close_provider is not None:
                await close_provider()
        if auth is not None:
            await auth.close()
        if web_search is not None:
            await web_search.close()
        close = getattr(repository, "close", None)
        if close is not None:
            await close()


app = FastAPI(title="AURA AI API", version=API_VERSION, lifespan=lifespan)

silence_websocket_frame_logs()
# Added innermost first: CORS wraps everything so that error responses carry its headers.
app.add_middleware(RequestGuardMiddleware)
app.add_middleware(SafeErrorMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_WEB_ORIGINS,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
    expose_headers=["Retry-After", "X-Audio-Duration-Seconds", "X-Audio-Sample-Rate-Hz"],
)
app.state.allowed_web_origins = ALLOWED_WEB_ORIGINS
app.include_router(speech_router)
app.include_router(speech_session_router)


@app.exception_handler(RequestValidationError)
async def validation_error_without_input(
    request: Request, error: RequestValidationError
) -> JSONResponse:
    """FastAPI's default 422 echoes the submitted values back; report only where and why."""
    del request
    detail = [
        {
            "loc": [part if isinstance(part, int) else str(part)[:64] for part in item["loc"]],
            "msg": item["msg"],
            "type": item["type"],
        }
        for item in error.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422)


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    service: Literal["aura-api"]
    version: Literal["0.4.0"]  # keep equal to API_VERSION


class ChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID | None = None
    message: str = Field(min_length=1, max_length=4000, pattern=r".*\S.*")
    locale: str | None = Field(default=None, min_length=2, max_length=35)
    # Optional preferences; anything the server has not configured falls back to its default.
    provider: str | None = Field(default=None, min_length=1, max_length=64)
    model: str | None = Field(default=None, min_length=1, max_length=100)
    # Barge-in: the user spoke over the previous reply. Used for this answer only, never stored.
    is_barge_in: bool = False
    interrupted_reply: str | None = Field(default=None, max_length=20_000)

    @field_validator("message")
    @classmethod
    def message_must_not_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("message must contain non-whitespace characters")
        return normalized


class ChatSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    url: str


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    message_id: UUID
    role: Literal["assistant"]
    content: str
    created_at: datetime
    provider: str | None = None  # what actually produced this reply
    model: str | None = None
    # Web pages searched for this reply. Sent with the live reply only; history has none.
    sources: list[ChatSource] = Field(default_factory=list)


class ChatHistoryMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: UUID
    role: MessageRole
    content: str
    created_at: datetime


class ChatHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    messages: list[ChatHistoryMessage]


class ConversationSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversations: list[ConversationSummaryResponse]


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name) or default)
    except ValueError:
        return default
    return max(minimum, min(value, maximum))


def create_chat_provider() -> ChatProvider:
    """Select the default chat provider.

    Precedence: explicit ``AURA_LLM_PROVIDER`` (claude | gemini | sarvam | openai_compatible |
    echo), then ``ANTHROPIC_API_KEY``, then the legacy ``AURA_LLM_*`` settings, then a Gemini key,
    then ``SARVAM_API_KEY`` (Sarvam-105B), then the echo placeholder. Echo is a stand-in that repeats the input; it is never real AI.
    """
    choice = (os.getenv("AURA_LLM_PROVIDER") or "").strip().lower()
    base_url = os.getenv("AURA_LLM_BASE_URL")
    model = os.getenv("AURA_LLM_MODEL")
    api_key = os.getenv("AURA_LLM_API_KEY")
    sarvam_key = os.getenv("SARVAM_API_KEY")
    legacy_configured = bool(base_url or model or api_key)

    if choice == "echo":
        return EchoChatProvider()
    if choice == "claude" or (not choice and _claude_key()):
        if not _claude_key():
            raise RuntimeError("ANTHROPIC_API_KEY is required when AURA_LLM_PROVIDER=claude")
        return _create_claude()
    if choice == "gemini" or (not choice and not legacy_configured and _gemini_key()):
        if not _gemini_key():
            raise RuntimeError("GEMINI_API_KEY is required when AURA_LLM_PROVIDER=gemini")
        return _create_gemini()
    if choice == "sarvam" or (not choice and not legacy_configured and sarvam_key):
        key = api_key or sarvam_key
        if not key:
            raise RuntimeError("SARVAM_API_KEY is required when AURA_LLM_PROVIDER=sarvam")
        return SarvamChatProvider(
            api_key=key,
            model=model or SARVAM_DEFAULT_MODEL,
            base_url=base_url or SARVAM_DEFAULT_BASE_URL,
            reasoning_effort=(os.getenv("AURA_LLM_REASONING_EFFORT") or "low").strip().lower(),
            max_tokens=_int_env("AURA_LLM_MAX_TOKENS", SARVAM_DEFAULT_MAX_TOKENS, 256, 128_000),
        )
    if choice not in ("", "openai_compatible"):
        raise RuntimeError("AURA_LLM_PROVIDER must be claude, gemini, sarvam, openai_compatible or echo")
    if not legacy_configured:
        return EchoChatProvider()
    if not base_url or not model:
        raise RuntimeError("AURA_LLM_BASE_URL and AURA_LLM_MODEL are required to configure an LLM")
    return OpenAICompatibleChatProvider(base_url=base_url, model=model, api_key=api_key)


def create_chat_alternatives(default: ChatProvider) -> dict[str, ChatProvider]:
    """The other configured chat providers, used for requests that name one and for fallback.

    Each uses its own key and defaults. ``AURA_LLM_*`` values belong to the default provider,
    except behind a Claude or Gemini default, where they describe the OpenAI-compatible endpoint.
    """
    name = getattr(default, "provider_name", "")
    if name not in ("claude", "gemini", "sarvam", "openai_compatible"):  # echo stands alone
        return {}
    alternatives: dict[str, ChatProvider] = {}
    if name != "claude" and _claude_key():
        alternatives["claude"] = _create_claude()
    if name != "gemini" and _gemini_key():
        alternatives["gemini"] = _create_gemini()
    sarvam_key = os.getenv("SARVAM_API_KEY")
    if name != "sarvam" and sarvam_key:
        alternatives["sarvam"] = SarvamChatProvider(api_key=sarvam_key)
    base_url, model = os.getenv("AURA_LLM_BASE_URL"), os.getenv("AURA_LLM_MODEL")
    if name in ("claude", "gemini") and base_url and model:
        alternatives["openai_compatible"] = OpenAICompatibleChatProvider(
            base_url=base_url, model=model, api_key=os.getenv("AURA_LLM_API_KEY")
        )
    return alternatives


def _claude_key() -> str:
    return (os.getenv("ANTHROPIC_API_KEY") or "").strip()


def _create_claude() -> ClaudeChatProvider:
    return ClaudeChatProvider(
        api_key=_claude_key(),
        model=(os.getenv("AURA_CLAUDE_CHAT_MODEL") or "").strip() or CLAUDE_DEFAULT_MODEL,
        base_url=(os.getenv("AURA_CLAUDE_BASE_URL") or "").strip() or CLAUDE_DEFAULT_BASE_URL,
        max_tokens=_int_env("AURA_LLM_MAX_TOKENS", CLAUDE_DEFAULT_MAX_TOKENS, 256, 64_000),
    )


def _gemini_key() -> str:
    return (os.getenv("GEMINI_API_KEY") or os.getenv("AURA_SPEECH_GEMINI_API_KEY") or "").strip()


def _create_gemini() -> GeminiChatProvider:
    return GeminiChatProvider(
        api_key=_gemini_key(),
        model=os.getenv("AURA_GEMINI_CHAT_MODEL") or GEMINI_DEFAULT_MODEL,
        max_output_tokens=_int_env(
            "AURA_LLM_MAX_TOKENS", GEMINI_DEFAULT_MAX_TOKENS, 256, 65_536
        ),
    )


def read_profile_enabled() -> bool:
    """``AURA_USER_PROFILE_ENABLED``; on unless set to false. Profiles need a signed-in user."""
    value = (os.getenv("AURA_USER_PROFILE_ENABLED") or "").strip().lower()
    return value not in ("0", "false", "no", "off")


def read_chat_allowed_models() -> dict[str, frozenset[str]]:
    """Parse ``AURA_LLM_ALLOWED_MODELS``: comma-separated ``provider:model`` pairs."""
    allowed: dict[str, set[str]] = {}
    for item in (os.getenv("AURA_LLM_ALLOWED_MODELS") or "").split(","):
        provider, _, model = item.strip().partition(":")
        if provider and model:
            allowed.setdefault(provider.lower(), set()).add(model)
    return {name: frozenset(models) for name, models in allowed.items()}


def _model_list(name: str) -> list[str]:
    return [item.strip() for item in (os.getenv(name) or "").split(",") if item.strip()]


def create_speech_recognition_provider() -> SpeechRecognitionProvider | None:
    """Batch ASR from whatever is configured (Sarvam, ElevenLabs, OpenAI), or ``None``."""
    return build_recognition_provider(_create_openai_recognition())


def _create_openai_recognition() -> OpenAISpeechRecognitionProvider | None:
    api_key = os.getenv("AURA_SPEECH_OPENAI_API_KEY")
    model = os.getenv("AURA_SPEECH_ASR_MODEL")
    if not api_key or not model:
        return None
    return OpenAISpeechRecognitionProvider(
        api_key=api_key,
        model=model,
        base_url=os.getenv("AURA_SPEECH_OPENAI_BASE_URL") or OPENAI_DEFAULT_BASE_URL,
        allowed_models=_model_list("AURA_SPEECH_ASR_ALLOWED_MODELS"),
    )


def create_speech_synthesis_provider() -> SpeechSynthesisProvider | None:
    """TTS from whatever is configured (ElevenLabs, Sarvam, OpenAI), or ``None``."""
    return build_synthesis_provider(_create_openai_synthesis())


def _create_openai_synthesis() -> OpenAISpeechSynthesisProvider | None:
    api_key = os.getenv("AURA_SPEECH_OPENAI_API_KEY")
    model = os.getenv("AURA_SPEECH_TTS_MODEL")
    if not api_key or not model:
        return None
    return OpenAISpeechSynthesisProvider(
        api_key=api_key,
        model=model,
        default_voice=os.getenv("AURA_SPEECH_TTS_VOICE") or DEFAULT_TTS_VOICE,
        base_url=os.getenv("AURA_SPEECH_OPENAI_BASE_URL") or OPENAI_DEFAULT_BASE_URL,
        allowed_models=_model_list("AURA_SPEECH_TTS_ALLOWED_MODELS"),
    )


def create_streaming_recognition_provider() -> StreamingSpeechRecognitionProvider | None:
    """Build the streaming ASR provider (one adapter, or the router when several are configured).

    All selection rules live in ``aura_api.providers.speech.factory``. Returns ``None`` when no
    streaming provider is configured (clients then use the batch fallback).
    """
    return build_streaming_provider()


def read_stream_max_seconds() -> int:
    """Session length limit, clamped below Gemini's documented 10-minute maximum."""
    try:
        value = int(os.getenv("AURA_SPEECH_STREAM_MAX_SECONDS") or DEFAULT_MAX_SESSION_SECONDS)
    except ValueError:
        return DEFAULT_MAX_SESSION_SECONDS
    return max(30, min(value, 590))


def get_chat_provider(request: Request) -> ChatProvider:
    """Return the active adapter configured for this API process."""
    return request.app.state.chat_provider


def get_conversation_repository(request: Request) -> ConversationRepository:
    return request.app.state.conversation_repository


class ProviderStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None
    is_ai: bool | None = None
    # Names only, never settings. ``strategy``: routed streaming speech. ``candidates``: the
    # providers a request may name, when there are several (chat or routed streaming speech).
    strategy: str | None = None
    candidates: list[str] | None = None


class WebSearchStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    provider: Literal["serper"] | None


class ProvidersResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat: ProviderStatus
    streaming_speech: ProviderStatus
    batch_speech: ProviderStatus
    web_search: WebSearchStatus


def _streaming_status(streaming: object | None) -> ProviderStatus:
    if streaming is None:
        return ProviderStatus(provider=None)
    describe = getattr(streaming, "describe", None)
    if callable(describe):  # the routing layer
        info = describe()
        order = [str(name) for name in info.get("order", [])]
        return ProviderStatus(
            provider=order[0] if order else None,
            strategy=str(info.get("strategy")),
            candidates=order,
        )
    return ProviderStatus(provider=getattr(streaming, "provider_name", None))


def _batch_status(batch: object | None) -> ProviderStatus:
    if batch is None:
        return ProviderStatus(provider=None)
    describe = getattr(batch, "describe", None)
    if not callable(describe):
        return ProviderStatus(provider=getattr(batch, "provider_name", None))
    order = [str(name) for name in describe()["order"]]
    return ProviderStatus(
        provider=order[0] if order else None,
        candidates=order if len(order) > 1 else None,
    )


@app.get("/api/v1/providers", response_model=ProvidersResponse, tags=["health"])
async def get_providers(request: Request) -> ProvidersResponse:
    """Report which providers are active (names only; never credentials or settings)."""
    state = request.app.state
    chat_name = getattr(state.chat_provider, "provider_name", "unknown")
    streaming = state.streaming_recognition_provider
    batch = state.speech_recognition_provider
    alternatives = list(state.chat_alternatives)
    return ProvidersResponse(
        chat=ProviderStatus(
            provider=chat_name,
            is_ai=chat_name != "echo",
            candidates=[chat_name, *alternatives] if alternatives else None,
        ),
        streaming_speech=_streaming_status(streaming),
        batch_speech=_batch_status(batch),
        web_search=WebSearchStatus(
            enabled=state.web_search is not None,
            provider="serper" if state.web_search is not None else None,
        ),
    )


@app.get("/api/v1/health", response_model=HealthResponse, tags=["health"])
async def get_health() -> HealthResponse:
    """Return the process health state (not dependency readiness)."""
    return HealthResponse(status="ok", service="aura-api", version=API_VERSION)


@app.post(
    "/api/v1/chat/messages",
    response_model=ChatMessageResponse,
    responses={
        **GUARD_RESPONSES,
        401: {"model": ErrorResponse, "description": "A valid access token is required."},
        503: {"model": ErrorResponse, "description": "Authentication is unavailable."},
        404: {"model": ErrorResponse, "description": "The conversation does not exist."},
        502: {"model": ErrorResponse, "description": "The chat provider failed."},
    },
    tags=["chat"],
)
async def create_chat_message(
    request: ChatMessageRequest,
    http_request: Request,
    provider: ChatProvider = Depends(get_chat_provider),
    repository: ConversationRepository = Depends(get_conversation_repository),
    user_id: UUID | None = Depends(current_user_id),
) -> ChatMessageResponse:
    """Create an assistant reply through the configured provider interface."""
    if request.conversation_id is not None:
        existing_messages = await repository.read_messages(request.conversation_id, user_id)
        if existing_messages is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        history = [ChatTurn(role=item.role, content=item.content) for item in existing_messages]
    else:
        history = []
    profiled = user_id is not None and http_request.app.state.user_profile_enabled
    blocks = [build_barge_in_block(request.interrupted_reply, request.is_barge_in)]
    if profiled:
        blocks.append(await _profile_block(repository, user_id, history, request.message))
    search = _search_session(http_request, user_id)
    content, used_provider, used_model = await _reply_with_preference(
        http_request, provider, request, history, "\n".join(filter(None, blocks)) or None, search
    )
    try:
        conversation_id, _, assistant_message = await repository.store_exchange(
            request.conversation_id,
            request.message,
            content,
            request.locale,
            user_id=user_id,
        )
    except ConversationNotFound as error:
        raise HTTPException(status_code=404, detail="Conversation not found") from error
    if profiled:
        await _save_profile(repository, user_id, history, request.message)
    return ChatMessageResponse(
        conversation_id=conversation_id,
        message_id=assistant_message.message_id,
        role="assistant",
        content=assistant_message.content,
        created_at=assistant_message.created_at,
        provider=used_provider,
        model=used_model,
        sources=[
            ChatSource(title=source.title, url=source.url)
            for source in (search.sources() if search else [])
        ],
    )


def _search_session(http_request: Request, user_id: UUID | None) -> SearchSession | None:
    """Web search for this message, when configured and the caller may use it."""
    state = http_request.app.state
    if state.web_search is None or not web_search_permitted(http_request, user_id):
        return None
    key = search_quota_key(http_request, user_id)
    return SearchSession(state.web_search, lambda: take_search_slot(state.search_limiter, key))


def _next_profile(stored: dict | None, history: list[ChatTurn], message: str) -> dict:
    """Add this message. A new user's profile is first seeded from the conversation so far."""
    if not stored:
        stored = update_profile(None, [turn.content for turn in history if turn.role == "user"])
    return update_profile(stored, [message])


async def _profile_block(
    repository: ConversationRepository, user_id: UUID, history: list[ChatTurn], message: str
) -> str | None:
    # The profile only refines a reply, so a storage problem must never block one.
    try:
        stored = await repository.read_profile(user_id)
        return build_profile_block(_next_profile(stored, history, message))
    except Exception as error:
        logger.warning("Profile read failed: error=%s", type(error).__name__)
        return None


async def _save_profile(
    repository: ConversationRepository, user_id: UUID, history: list[ChatTurn], message: str
) -> None:
    try:
        await repository.update_profile(
            user_id, lambda stored: _next_profile(stored, history, message)
        )
    except Exception as error:
        logger.warning("Profile update failed: error=%s", type(error).__name__)


async def _reply_with_preference(
    http_request: Request,
    default: ChatProvider,
    request: ChatMessageRequest,
    history: list[ChatTurn],
    context: str | None = None,
    search: SearchSession | None = None,
) -> tuple[str, str | None, str | None]:
    """Route one request across the configured providers. Returns what was used."""
    state = http_request.app.state
    router = ChatRouter(
        default, state.chat_alternatives, state.chat_allowed_models, state.chat_health
    )
    try:
        return await router.route(
            request.message,
            request.locale,
            history,
            request.provider,
            request.model,
            context=context,
            search=search,
        )
    except ChatProviderError:
        logger.warning("No chat provider could reply")
        raise HTTPException(status_code=502, detail="The AI provider could not reply") from None


@app.get(
    "/api/v1/chat/conversations/{conversation_id}/messages",
    response_model=ChatHistoryResponse,
    responses={
        401: {"model": ErrorResponse, "description": "A valid access token is required."},
        503: {"model": ErrorResponse, "description": "Authentication is unavailable."},
        404: {"model": ErrorResponse, "description": "The conversation does not exist."},
    },
    tags=["chat"],
)
async def get_chat_history(
    conversation_id: UUID,
    repository: ConversationRepository = Depends(get_conversation_repository),
    user_id: UUID | None = Depends(current_user_id),
) -> ChatHistoryResponse:
    """Return the stored messages for a conversation in chronological order."""
    messages = await repository.read_messages(conversation_id, user_id)
    if messages is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return ChatHistoryResponse(
        conversation_id=conversation_id,
        messages=[
            ChatHistoryMessage(
                message_id=message.message_id,
                role=message.role,
                content=message.content,
                created_at=message.created_at,
            )
            for message in messages
        ],
    )


@app.get(
    "/api/v1/chat/conversations",
    response_model=ConversationListResponse,
    responses={
        401: {"model": ErrorResponse, "description": "A valid access token is required."},
        503: {"model": ErrorResponse, "description": "Authentication is unavailable."},
    },
    tags=["chat"],
)
async def list_chat_conversations(
    repository: ConversationRepository = Depends(get_conversation_repository),
    user_id: UUID | None = Depends(current_user_id),
) -> ConversationListResponse:
    """The signed-in user's conversations, newest first. Empty when authentication is off."""
    summaries = [] if user_id is None else await repository.list_conversations(user_id)
    return ConversationListResponse(
        conversations=[
            ConversationSummaryResponse(
                conversation_id=item.conversation_id,
                title=item.title,
                created_at=item.created_at,
                updated_at=item.updated_at,
            )
            for item in summaries
        ]
    )


@app.delete(
    "/api/v1/chat/conversations/{conversation_id}",
    status_code=204,
    response_class=Response,
    responses={
        401: {"model": ErrorResponse, "description": "A valid access token is required."},
        403: {"model": ErrorResponse, "description": "Origin not allowed."},
        503: {"model": ErrorResponse, "description": "Authentication is unavailable."},
        404: {"model": ErrorResponse, "description": "The conversation does not exist."},
    },
    tags=["chat"],
)
async def delete_chat_conversation(
    conversation_id: UUID,
    repository: ConversationRepository = Depends(get_conversation_repository),
    user_id: UUID | None = Depends(current_user_id),
) -> Response:
    """Permanently delete one conversation and its messages."""
    if not await repository.delete_conversation(conversation_id, user_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return Response(status_code=204)
