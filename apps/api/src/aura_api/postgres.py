"""PostgreSQL conversation repository, compatible with Supabase Postgres."""

from datetime import datetime
from uuid import UUID, uuid4

import asyncpg

from aura_api.conversations import (
    ConversationNotFound,
    StoredMessage,
)


class PostgresConversationRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, database_url: str) -> "PostgresConversationRepository":
        pool = await asyncpg.create_pool(database_url, min_size=1, max_size=10)
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def store_exchange(
        self,
        conversation_id: UUID | None,
        user_content: str,
        assistant_content: str,
        locale: str | None,
    ) -> tuple[UUID, StoredMessage, StoredMessage]:
        async with self._pool.acquire() as connection:
            async with connection.transaction():
                if conversation_id is None:
                    conversation_id = uuid4()
                    await connection.execute(
                        "INSERT INTO aura_conversations (id) VALUES ($1)", conversation_id
                    )
                else:
                    existing = await connection.fetchval(
                        "SELECT id FROM aura_conversations WHERE id = $1 FOR UPDATE",
                        conversation_id,
                    )
                    if existing is None:
                        raise ConversationNotFound

                user_message = StoredMessage(
                    uuid4(), "user", user_content, await self._now(connection)
                )
                assistant_message = StoredMessage(
                    uuid4(), "assistant", assistant_content, user_message.created_at
                )
                await connection.executemany(
                    """INSERT INTO aura_chat_messages
                       (id, conversation_id, role, content, locale, created_at)
                       VALUES ($1, $2, $3, $4, $5, $6)""",
                    [
                        (
                            user_message.message_id,
                            conversation_id,
                            user_message.role,
                            user_message.content,
                            locale,
                            user_message.created_at,
                        ),
                        (
                            assistant_message.message_id,
                            conversation_id,
                            assistant_message.role,
                            assistant_message.content,
                            locale,
                            assistant_message.created_at,
                        ),
                    ],
                )
                await connection.execute(
                    "UPDATE aura_conversations SET updated_at = $2 WHERE id = $1",
                    conversation_id,
                    user_message.created_at,
                )
                return conversation_id, user_message, assistant_message

    async def read_messages(self, conversation_id: UUID) -> list[StoredMessage] | None:
        async with self._pool.acquire() as connection:
            exists = await connection.fetchval(
                "SELECT id FROM aura_conversations WHERE id = $1", conversation_id
            )
            if exists is None:
                return None
            rows = await connection.fetch(
                """SELECT id, role, content, created_at FROM aura_chat_messages
                   WHERE conversation_id = $1 ORDER BY ordinal""",
                conversation_id,
            )
        return [
            StoredMessage(
                message_id=row["id"],
                role=row["role"],
                content=row["content"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    @staticmethod
    async def _now(connection: asyncpg.Connection) -> datetime:
        return await connection.fetchval("SELECT now()")
