from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True, slots=True)
class ChatTurn:
    """A prior user or assistant turn supplied as model context."""

    role: Literal["user", "assistant"]
    content: str


class ChatProvider(Protocol):
    """Interface implemented by chat model providers."""

    async def reply(
        self,
        message: str,
        locale: str | None = None,
        history: Sequence[ChatTurn] = (),
    ) -> str:
        """Return an assistant reply to a user message."""


class EchoChatProvider:
    """Credential-free placeholder used until an LLM adapter is configured."""

    async def reply(
        self,
        message: str,
        locale: str | None = None,
        history: Sequence[ChatTurn] = (),
    ) -> str:
        del locale, history
        return f"I received your message: {message}"
