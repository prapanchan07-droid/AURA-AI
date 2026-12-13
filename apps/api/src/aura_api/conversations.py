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


@dataclass(frozen=True, slots=True)
class ConversationSummary:
    conversation_id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


MAX_LISTED_CONVERSATIONS = 100
_TITLE_LENGTH = 60


def title_from_message(content: str) -> str:
    """A one-line title taken from the conversation's first user message."""
    text = " ".join(content.split())
    return text if len(text) <= _TITLE_LENGTH else f"{text[: _TITLE_LENGTH - 1].rstrip()}\u2026"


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

    async def list_conversations(self, user_id: UUID) -> list[ConversationSummary]:
        """The user's own conversations, most recently used first.

        There is deliberately no anonymous listing: it would show every visitor's chats.
        """

    async def delete_conversation(self, conversation_id: UUID, user_id: UUID | None = None) -> bool:
        """Delete a conversation and its messages. False if ``user_id`` owns no such one."""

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

    async def list_conversations(self, user_id: UUID) -> list[ConversationSummary]:
        async with self._lock:
            summaries = [
                ConversationSummary(
                    conversation_id,
                    title_from_message(messages[0].content),
                    messages[0].created_at,
                    messages[-1].created_at,
                )
                for conversation_id, messages in self._messages.items()
                if messages and self._owners[conversation_id] == user_id
            ]
        summaries.sort(key=lambda item: item.updated_at, reverse=True)
        return summaries[:MAX_LISTED_CONVERSATIONS]

    async def delete_conversation(self, conversation_id: UUID, user_id: UUID | None = None) -> bool:
        async with self._lock:
            if not self._owns(conversation_id, user_id):
                return False
            del self._messages[conversation_id]
            del self._owners[conversation_id]
            return True

    def _owns(self, conversation_id: UUID, user_id: UUID | None) -> bool:
        return conversation_id in self._messages and self._owners[conversation_id] == user_id

    async def read_profile(self, user_id: UUID) -> dict | None:
        async with self._lock:
            return self._profiles.get(user_id)

    async def update_profile(self, user_id: UUID, update: ProfileUpdater) -> None:
        async with self._lock:
            self._profiles[user_id] = update(self._profiles.get(user_id))
