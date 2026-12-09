from typing import Protocol


class ChatProvider(Protocol):
    """Interface implemented by chat model providers."""

    async def reply(self, message: str, locale: str | None = None) -> str:
        """Return an assistant reply to a user message."""


class EchoChatProvider:
    """Credential-free placeholder used until an LLM adapter is configured."""

    async def reply(self, message: str, locale: str | None = None) -> str:
        del locale
        return f"I received your message: {message}"
