"""OpenAI-compatible chat-completions adapter, configured by URL and model."""

from collections.abc import Sequence

import httpx

from aura_api.providers.chat import ChatTurn


class ChatCompletionResponseError(RuntimeError):
    """Raised when a compatible endpoint returns an unusable assistant reply."""


class OpenAICompatibleChatProvider:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def reply(
        self,
        message: str,
        locale: str | None = None,
        history: Sequence[ChatTurn] = (),
    ) -> str:
        messages: list[dict[str, str]] = []
        if locale:
            messages.append(
                {
                    "role": "system",
                    "content": f"Reply in the language identified by this BCP 47 tag: {locale}.",
                }
            )
        messages.extend({"role": turn.role, "content": turn.content} for turn in history)
        messages.append({"role": "user", "content": message})

        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        response = await self._client.post(
            f"{self._base_url}/chat/completions",
            headers=headers,
            json={"model": self._model, "messages": messages},
        )
        response.raise_for_status()
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (IndexError, KeyError, TypeError) as error:
            raise ChatCompletionResponseError(
                "The chat-completions response did not contain an assistant message"
            ) from error
        if not isinstance(content, str) or not content.strip():
            raise ChatCompletionResponseError("The assistant reply was empty")
        return content.strip()
