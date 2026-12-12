"""PostgreSQL conversation ordering with an in-memory asyncpg stand-in."""

import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID

from aura_api.postgres import PostgresConversationRepository


class FakeConnection:
    def __init__(self) -> None:
        self.conversations: set[UUID] = set()
        self.rows: list[dict] = []
        self.next_ordinal = 1
        self.now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        self.read_query = ""

    @asynccontextmanager
    async def transaction(self):
        yield self

    async def execute(self, query: str, *args):
        if "INSERT INTO aura_conversations" in query:
            self.conversations.add(args[0])

    async def executemany(self, query: str, rows) -> None:
        for message_id, conversation_id, role, content, locale, created_at in rows:
            self.rows.append(
                {
                    "id": message_id,
                    "conversation_id": conversation_id,
                    "role": role,
                    "content": content,
                    "locale": locale,
                    "created_at": created_at,
                    "ordinal": self.next_ordinal,
                }
            )
            self.next_ordinal += 1

    async def fetchval(self, query: str, *args):
        if "SELECT now()" in query:
            return self.now
        if "SELECT id FROM aura_conversations" in query:
            return args[0] if args[0] in self.conversations else None
        raise AssertionError(f"Unexpected fetchval query: {query}")

    async def fetch(self, query: str, conversation_id: UUID):
        self.read_query = query
        rows = [row for row in self.rows if row["conversation_id"] == conversation_id]
        if "ORDER BY ordinal" in query:
            rows.sort(key=lambda row: row["ordinal"])
        else:
            rows.reverse()
        return rows


class FakePool:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


class ConversationPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_multi_turn_history_is_read_in_exact_ordinal_order(self) -> None:
        connection = FakeConnection()
        repository = PostgresConversationRepository(FakePool(connection))  # type: ignore[arg-type]
        conversation_id, _, _ = await repository.store_exchange(
            None, "Please answer briefly in Tamil.", "Understood.", "ta-IN"
        )
        await repository.store_exchange(conversation_id, "First question", "First answer", "ta-IN")
        await repository.store_exchange(conversation_id, "Second question", "Second answer", "ta-IN")

        history = await repository.read_messages(conversation_id)

        self.assertEqual(
            [(message.role, message.content) for message in history or []],
            [
                ("user", "Please answer briefly in Tamil."),
                ("assistant", "Understood."),
                ("user", "First question"),
                ("assistant", "First answer"),
                ("user", "Second question"),
                ("assistant", "Second answer"),
            ],
        )
        self.assertIn("ORDER BY ordinal", connection.read_query)


if __name__ == "__main__":
    unittest.main()
