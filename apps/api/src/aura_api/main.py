import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, field_validator

from aura_api.conversations import (
    ConversationNotFound,
    ConversationRepository,
    InMemoryConversationRepository,
    MessageRole,
)
from aura_api.postgres import PostgresConversationRepository
from aura_api.providers.chat import ChatProvider, ChatTurn, EchoChatProvider
from aura_api.providers.chat_completions import OpenAICompatibleChatProvider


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
        provider = create_chat_provider()
    except Exception:
        close_repository = getattr(repository, "close", None)
        if close_repository is not None:
            await close_repository()
        raise
    app.state.conversation_repository = repository
    app.state.chat_provider = provider
    try:
        yield
    finally:
        close_provider = getattr(provider, "close", None)
        if close_provider is not None:
            await close_provider()
        close = getattr(repository, "close", None)
        if close is not None:
            await close()


app = FastAPI(title="AURA AI API", version="0.3.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str = "aura-api"
    version: str = "0.3.0"


class ChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID | None = None
    message: str = Field(min_length=1, max_length=4000, pattern=r".*\S.*")
    locale: str | None = Field(default=None, min_length=2, max_length=35)

    @field_validator("message")
    @classmethod
    def message_must_not_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("message must contain non-whitespace characters")
        return normalized


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    message_id: UUID
    role: Literal["assistant"]
    content: str
    created_at: datetime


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


def create_chat_provider() -> ChatProvider:
    base_url = os.getenv("AURA_LLM_BASE_URL")
    model = os.getenv("AURA_LLM_MODEL")
    api_key = os.getenv("AURA_LLM_API_KEY")
    if not base_url and not model and not api_key:
        return EchoChatProvider()
    if not base_url or not model:
        raise RuntimeError("AURA_LLM_BASE_URL and AURA_LLM_MODEL are required to configure an LLM")
    return OpenAICompatibleChatProvider(base_url=base_url, model=model, api_key=api_key)


def get_chat_provider(request: Request) -> ChatProvider:
    """Return the active adapter configured for this API process."""
    return request.app.state.chat_provider


def get_conversation_repository(request: Request) -> ConversationRepository:
    return request.app.state.conversation_repository


@app.get("/api/v1/health", response_model=HealthResponse, tags=["health"])
async def get_health() -> HealthResponse:
    """Return the process health state (not dependency readiness)."""
    return HealthResponse()


@app.post(
    "/api/v1/chat/messages",
    response_model=ChatMessageResponse,
    tags=["chat"],
)
async def create_chat_message(
    request: ChatMessageRequest,
    provider: ChatProvider = Depends(get_chat_provider),
    repository: ConversationRepository = Depends(get_conversation_repository),
) -> ChatMessageResponse:
    """Create an assistant reply through the configured provider interface."""
    if request.conversation_id is not None:
        existing_messages = await repository.read_messages(request.conversation_id)
        if existing_messages is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        history = [ChatTurn(role=item.role, content=item.content) for item in existing_messages]
    else:
        history = []
    content = await provider.reply(request.message, request.locale, history)
    try:
        conversation_id, _, assistant_message = await repository.store_exchange(
            request.conversation_id,
            request.message,
            content,
            request.locale,
        )
    except ConversationNotFound as error:
        raise HTTPException(status_code=404, detail="Conversation not found") from error
    return ChatMessageResponse(
        conversation_id=conversation_id,
        message_id=assistant_message.message_id,
        role="assistant",
        content=assistant_message.content,
        created_at=assistant_message.created_at,
    )


@app.get(
    "/api/v1/chat/conversations/{conversation_id}/messages",
    response_model=ChatHistoryResponse,
    tags=["chat"],
)
async def get_chat_history(
    conversation_id: UUID,
    repository: ConversationRepository = Depends(get_conversation_repository),
) -> ChatHistoryResponse:
    """Return the stored messages for a conversation in chronological order."""
    messages = await repository.read_messages(conversation_id)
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
