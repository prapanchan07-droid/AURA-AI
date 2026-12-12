"""Conversation storage contracts and the credential-free local implementation."""

import asyncio
from collections.abc import Callable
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


ProfileUpdater = Callable[[dict | None], dict]


class ConversationRepository(Protocol):
    """Storage boundary shared by local and PostgreSQL conversation adapters."""

    async def store_exchange(
        self,
        conversation_id: UUID | None,
        user_content: str,
        assistant_content: str,
        locale: str | None,
        user_id: UUID | None = None,
    ) -> tuple[UUID, StoredMessage, StoredMessage]:
        """Persist a complete exchange atomically and return both messages.

        Raises ``ConversationNotFound`` unless the conversation belongs to ``user_id``.
        """

    async def read_messages(
        self, conversation_id: UUID, user_id: UUID | None = None
    ) -> list[StoredMessage] | None:
        """Ordered messages, or None if ``user_id`` owns no such conversation.

        ``None`` is the anonymous owner used when auth is off; it sees only unowned rows.
        """

    async def read_profile(self, user_id: UUID) -> dict | None:
        """The user's stored profile counters, if any."""

    async def update_profile(self, user_id: UUID, update: ProfileUpdater) -> None:
        """Replace the user's profile with ``update(stored)`` atomically."""


class InMemoryConversationRepository:
    """Process-local fallback for development when no database URL is configured."""

    def __init__(self) -> None:
        self._messages: dict[UUID, list[StoredMessage]] = {}
        self._owners: dict[UUID, UUID | None] = {}
        self._profiles: dict[UUID, dict] = {}
        self._lock = asyncio.Lock()

    async def store_exchange(
        self,
        conversation_id: UUID | None,
        user_content: str,
        assistant_content: str,
        locale: str | None,
        user_id: UUID | None = None,
    ) -> tuple[UUID, StoredMessage, StoredMessage]:
        del locale
        async with self._lock:
            if conversation_id is None:
                conversation_id = uuid4()
                self._messages[conversation_id] = []
                self._owners[conversation_id] = user_id
            elif not self._owns(conversation_id, user_id):
                raise ConversationNotFound

            now = datetime.now(timezone.utc)
            user_message = StoredMessage(uuid4(), "user", user_content, now)
            assistant_message = StoredMessage(uuid4(), "assistant", assistant_content, now)
            self._messages[conversation_id].extend((user_message, assistant_message))
            return conversation_id, user_message, assistant_message

    async def read_messages(
        self, conversation_id: UUID, user_id: UUID | None = None
    ) -> list[StoredMessage] | None:
        async with self._lock:
            if not self._owns(conversation_id, user_id):
                return None
            return list(self._messages[conversation_id])

    def _owns(self, conversation_id: UUID, user_id: UUID | None) -> bool:
        return conversation_id in self._messages and self._owners[conversation_id] == user_id

    async def read_profile(self, user_id: UUID) -> dict | None:
        async with self._lock:
            return self._profiles.get(user_id)

    async def update_profile(self, user_id: UUID, update: ProfileUpdater) -> None:
        async with self._lock:
            self._profiles[user_id] = update(self._profiles.get(user_id))
