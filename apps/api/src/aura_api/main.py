from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, field_validator

from aura_api.providers.chat import ChatProvider, EchoChatProvider

app = FastAPI(title="AURA AI API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str = "aura-api"
    version: str = "0.1.0"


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


chat_provider: ChatProvider = EchoChatProvider()


def get_chat_provider() -> ChatProvider:
    """Return the active adapter; replace this dependency to configure a provider."""
    return chat_provider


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
) -> ChatMessageResponse:
    """Create an assistant reply through the configured provider interface."""
    content = await provider.reply(request.message, request.locale)
    return ChatMessageResponse(
        conversation_id=request.conversation_id or uuid4(),
        message_id=uuid4(),
        role="assistant",
        content=content,
        created_at=datetime.now(timezone.utc),
    )
