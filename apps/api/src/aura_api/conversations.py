"""Conversation storage contracts and the credential-free local implementation."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Protocol
from uuid import UUID, uuid4

MessageRole = Literal["user", "assistant"]


class ConversationNotFound(Exception):
    """Raised when a client refers to an unknown conversation."""


@dataclass(frozen=True, slots=True)
class StoredMessage:
    message_id: UUID
    role: MessageRole
    content: str
    created_at: datetime


class ConversationRepository(Protocol):
    """Storage boundary shared by local and PostgreSQL conversation adapters."""

    async def store_exchange(
        self,
        conversation_id: UUID | None,
        user_content: str,
        assistant_content: str,
        locale: str | None,
    ) -> tuple[UUID, StoredMessage, StoredMessage]:
        """Persist a complete exchange atomically and return both messages."""

    async def read_messages(self, conversation_id: UUID) -> list[StoredMessage] | None:
        """Return ordered messages, or None if the conversation does not exist."""


class InMemoryConversationRepository:
    """Process-local fallback for development when no database URL is configured."""

    def __init__(self) -> None:
        self._messages: dict[UUID, list[StoredMessage]] = {}
        self._lock = asyncio.Lock()

    async def store_exchange(
        self,
        conversation_id: UUID | None,
        user_content: str,
        assistant_content: str,
        locale: str | None,
    ) -> tuple[UUID, StoredMessage, StoredMessage]:
        del locale
        async with self._lock:
            if conversation_id is None:
                conversation_id = uuid4()
                self._messages[conversation_id] = []
            elif conversation_id not in self._messages:
                raise ConversationNotFound

            now = datetime.now(timezone.utc)
            user_message = StoredMessage(uuid4(), "user", user_content, now)
            assistant_message = StoredMessage(uuid4(), "assistant", assistant_content, now)
            self._messages[conversation_id].extend((user_message, assistant_message))
            return conversation_id, user_message, assistant_message

    async def read_messages(self, conversation_id: UUID) -> list[StoredMessage] | None:
        async with self._lock:
            messages = self._messages.get(conversation_id)
            return list(messages) if messages is not None else None
