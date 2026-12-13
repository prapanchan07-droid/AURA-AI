"""Claude chat adapter (Anthropic Messages API) behind ``ChatProvider``.

The key is sent only in the ``x-api-key`` header and is never logged or included in an exception
message. Neither are response bodies or user text.
"""

import logging
from collections.abc import Sequence

import httpx

from aura_api.providers.chat import ChatProviderError, ChatTurn, build_adaptation_block
from aura_api.providers.retry import TRANSIENT_STATUS_CODES
from aura_api.providers.search import MAX_SEARCHES_PER_MESSAGE, TOOL_NAME, SearchSession
from aura_api.providers.search.session import UNAVAILABLE
from aura_api.providers.sarvam_chat import MAX_HISTORY_TURNS, build_system_prompt

logger = logging.getLogger("aura_api.chat.claude")

DEFAULT_BASE_URL = "https://api.anthropic.com/v1"
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_MAX_TOKENS = 16_000  # a cap, not a target; thinking tokens count toward it
ANTHROPIC_VERSION = "2023-06-01"
# The API also reports internal errors (500) and overload (529), both worth another try.
_RETRYABLE = TRANSIENT_STATUS_CODES | {500, 529}
REFUSAL_REPLY = "I can't help with that request."


class ClaudeChatProvider:
    provider_name = "claude"
    supports_web_search = True

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        timeout_seconds: float = 60,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._model = model
        self._url = f"{base_url.rstrip('/')}/messages"
        self._max_tokens = max_tokens
        self._headers = {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION}
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    @property
    def model_name(self) -> str:
        return self._model

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def reply(
        self,
        message: str,
        locale: str | None = None,
        history: Sequence[ChatTurn] = (),
        model: str | None = None,
        context: str | None = None,
        search: SearchSession | None = None,
    ) -> str:
        system = build_system_prompt(locale)
        adaptation = build_adaptation_block(message, history)
        if adaptation:
            system = f"{system}\n{adaptation}"
        if context:
            system = f"{system}\n{context}"
        if search:
            system = f"{system}\n{search.system_note()}"
        turns = list(history[-MAX_HISTORY_TURNS:])
        while turns and turns[0].role != "user":  # a conversation must open with the user
            turns.pop(0)
        messages: list[dict] = [{"role": turn.role, "content": turn.content} for turn in turns]
        messages.append({"role": "user", "content": message})
        # No sampling or thinking settings: which ones are accepted differs between models.
        payload: dict = {
            "model": model or self._model,
            "max_tokens": self._max_tokens,
            "system": system,
            "messages": messages,
        }
        if search:
            payload["tools"] = [_search_tool(search)]
        searches = 0
        while True:
            content, stop_reason = await self._send(payload)
            calls = [block for block in content if block.get("type") == "tool_use"]
            if not (search and stop_reason == "tool_use" and calls):
                break
            if searches >= MAX_SEARCHES_PER_MESSAGE:
                break
            results = []
            for call in calls:  # every tool_use needs a result, even past the limit
                found = None
                if searches < MAX_SEARCHES_PER_MESSAGE and call.get("name") == TOOL_NAME:
                    searches += 1
                    arguments = call.get("input")
                    query = arguments.get("query") if isinstance(arguments, dict) else None
                    found = await search.run(query)
                result = {"type": "tool_result", "tool_use_id": call.get("id")}
                result["content"] = found or UNAVAILABLE
                if not found:
                    result["is_error"] = True
                results.append(result)
            # The assistant content goes back unchanged, thinking blocks included.
            messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": results})
            if searches >= MAX_SEARCHES_PER_MESSAGE:
                payload["tool_choice"] = {"type": "none"}  # now write the answer
        if stop_reason == "refusal":
            # A deliberate answer, not an outage: do not pass the request to another provider.
            if search:
                search.begin_attempt()  # no sources under a refusal
            return REFUSAL_REPLY
        try:
            text = "".join(
                block["text"] for block in content if block.get("type") == "text"
            ).strip()
        except (KeyError, TypeError):
            raise ChatProviderError("The chat provider response had no usable reply") from None
        if not text:
            raise ChatProviderError("The chat provider returned an empty reply")
        return text

    async def _send(self, payload: dict) -> tuple[list[dict], str | None]:
        """One Messages API call: the content blocks and the stop reason."""
        try:
            response = await self._client.post(self._url, headers=self._headers, json=payload)
        except httpx.HTTPError as error:
            logger.warning("Claude chat request failed: error=%s", type(error).__name__)
            raise ChatProviderError(
                "The chat provider could not be reached", transient=True
            ) from None
        status = response.status_code
        if status >= 300:
            logger.warning("Claude chat request rejected: status=%d", status)
            raise ChatProviderError(
                f"The chat provider returned HTTP {status}",
                status_code=status,
                transient=status in _RETRYABLE,
            )
        try:
            data = response.json()
            content = data["content"]
            stop_reason = data.get("stop_reason")
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ChatProviderError("The chat provider response had no usable reply") from None
        if not isinstance(content, list) or not all(isinstance(block, dict) for block in content):
            raise ChatProviderError("The chat provider response had no usable reply")
        return content, stop_reason


def _search_tool(search: SearchSession) -> dict:
    return {
        "name": TOOL_NAME,
        "description": search.tool_description,
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "The search query."}},
            "required": ["query"],
        },
    }
