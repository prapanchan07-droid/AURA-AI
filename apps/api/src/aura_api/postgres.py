"""PostgreSQL conversation repository, compatible with Supabase Postgres."""

import json
import os
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import asyncpg

from aura_api.conversations import (
    MAX_LISTED_CONVERSATIONS,
    ConversationNotFound,
    ConversationSummary,
    ProfileUpdater,
    StoredMessage,
    title_from_message,
)


_SCHEMA_READY = """
    SELECT to_regclass('aura_user_profiles') IS NOT NULL AND EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'aura_conversations' AND column_name = 'user_id')
"""
_TRANSACTION_POOLER_PORT = 6543  # Supabase's pooler, which cannot keep prepared statements


def statement_cache_size(database_url: str) -> int:
    """``AURA_DATABASE_STATEMENT_CACHE_SIZE``, else 0 behind a transaction pooler, else 100."""
    configured = (os.getenv("AURA_DATABASE_STATEMENT_CACHE_SIZE") or "").strip()
    if configured.isdigit():
        return int(configured)
    try:
        port = urlsplit(database_url).port
    except ValueError:
        return 100
    return 0 if port == _TRANSACTION_POOLER_PORT else 100


class PostgresConversationRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, database_url: str) -> "PostgresConversationRepository":
        try:
            pool = await asyncpg.create_pool(
                database_url,
                min_size=1,
                max_size=10,
                statement_cache_size=statement_cache_size(database_url),
            )
        except Exception as error:
            # Driver messages can quote parts of the connection string, so drop them entirely.
            raise RuntimeError(
                f"Could not connect to the database ({type(error).__name__})"
            ) from None
        try:
            async with pool.acquire() as connection:
                ready = await connection.fetchval(_SCHEMA_READY)
        except Exception as error:
            await pool.close()
            raise RuntimeError(
                f"Could not check the database schema ({type(error).__name__})"
            ) from None
        if not ready:
            await pool.close()
            raise RuntimeError(
                "The database schema is out of date: apply "
                "apps/api/migrations/0002_user_ownership_and_profiles.sql"
            )
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def store_exchange(
        self,
        conversation_id: UUID | None,
        user_content: str,
        assistant_content: str,
        locale: str | None,
        user_id: UUID | None = None,
    ) -> tuple[UUID, StoredMessage, StoredMessage]:
        async with self._pool.acquire() as connection:
            async with connection.transaction():
                if conversation_id is None:
                    conversation_id = uuid4()
                    await connection.execute(
                        "INSERT INTO aura_conversations (id, user_id) VALUES ($1, $2)",
                        conversation_id,
                        user_id,
                    )
                else:
                    existing = await connection.fetchval(
                        "SELECT id FROM aura_conversations WHERE id = $1 "
                        "AND user_id IS NOT DISTINCT FROM $2 FOR UPDATE",
                        conversation_id,
                        user_id,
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

    async def read_messages(
        self, conversation_id: UUID, user_id: UUID | None = None
    ) -> list[StoredMessage] | None:
        async with self._pool.acquire() as connection:
            exists = await connection.fetchval(
                "SELECT id FROM aura_conversations WHERE id = $1 "
                "AND user_id IS NOT DISTINCT FROM $2",
                conversation_id,
                user_id,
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

    async def list_conversations(self, user_id: UUID) -> list[ConversationSummary]:
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """SELECT c.id, c.created_at, c.updated_at, first.content
                   FROM aura_conversations c
                   JOIN LATERAL (
                       SELECT left(m.content, 200) AS content FROM aura_chat_messages m
                       WHERE m.conversation_id = c.id AND m.role = 'user'
                       ORDER BY m.ordinal LIMIT 1
                   ) first ON true
                   WHERE c.user_id = $1
                   ORDER BY c.updated_at DESC, c.id LIMIT $2""",
                user_id,
                MAX_LISTED_CONVERSATIONS,
            )
        return [
            ConversationSummary(
                row["id"],
                title_from_message(row["content"]),
                row["created_at"],
                row["updated_at"],
            )
            for row in rows
        ]

    async def delete_conversation(self, conversation_id: UUID, user_id: UUID | None = None) -> bool:
        async with self._pool.acquire() as connection:
            deleted = await connection.fetchval(
                "DELETE FROM aura_conversations WHERE id = $1 "
                "AND user_id IS NOT DISTINCT FROM $2 RETURNING id",
                conversation_id,
                user_id,
            )  # messages go with it (ON DELETE CASCADE)
        return deleted is not None

    async def read_profile(self, user_id: UUID) -> dict | None:
        async with self._pool.acquire() as connection:
            stored = await connection.fetchval(
                "SELECT profile FROM aura_user_profiles WHERE user_id = $1", user_id
            )
        return json.loads(stored) if stored else None

    async def update_profile(self, user_id: UUID, update: ProfileUpdater) -> None:
        async with self._pool.acquire() as connection:
            async with connection.transaction():
                await connection.execute(
                    "INSERT INTO aura_user_profiles (user_id) VALUES ($1) "
                    "ON CONFLICT (user_id) DO NOTHING",
                    user_id,
                )
                stored = await connection.fetchval(
                    "SELECT profile FROM aura_user_profiles WHERE user_id = $1 FOR UPDATE",
                    user_id,
                )
                await connection.execute(
                    "UPDATE aura_user_profiles SET profile = $2::jsonb, updated_at = now() "
                    "WHERE user_id = $1",
                    user_id,
                    json.dumps(update(json.loads(stored) or None)),
                )

    @staticmethod
    async def _now(connection: asyncpg.Connection) -> datetime:
        return await connection.fetchval("SELECT now()")
