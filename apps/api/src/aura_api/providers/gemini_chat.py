"""Gemini chat adapter (``generateContent`` REST API) behind ``ChatProvider``.

The key is sent only in the ``x-goog-api-key`` header, never in the URL, and is never logged or
included in an exception message. Neither are response bodies or user text.
"""

import logging
import re
from collections.abc import Sequence

import httpx

from aura_api.providers.chat import ChatProviderError, ChatTurn, build_adaptation_block
from aura_api.providers.search import MAX_SEARCHES_PER_MESSAGE, TOOL_NAME, SearchSession
from aura_api.providers.search.session import UNAVAILABLE
from aura_api.providers.sarvam_chat import MAX_HISTORY_TURNS, build_system_prompt

logger = logging.getLogger("aura_api.chat.gemini")

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_MAX_OUTPUT_TOKENS = 4096  # thinking tokens count toward this
_MODEL_ID = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class GeminiChatProvider:
    provider_name = "gemini"
    supports_web_search = True

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._model = self._model_id(model)
        self._base_url = base_url.rstrip("/")
        self._max_output_tokens = max_output_tokens
        self._headers = {"x-goog-api-key": api_key}
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    @staticmethod
    def _model_id(model: str) -> str:
        name = model.strip().removeprefix("models/")
        if not _MODEL_ID.match(name):  # it becomes part of the URL path
            raise ValueError("The Gemini chat model name is not valid")
        return name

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
        contents = [
            {"role": "model" if turn.role == "assistant" else "user",
             "parts": [{"text": turn.content}]}
            for turn in turns
        ]
        contents.append({"role": "user", "parts": [{"text": message}]})
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {"maxOutputTokens": self._max_output_tokens},
        }
        if search:
            payload["tools"] = [{"functionDeclarations": [_search_function(search)]}]
        name = self._model_id(model) if model else self._model
        searches = 0
        while True:
            content, parts = await self._send(name, payload)
            calls = [
                part["functionCall"] for part in parts
                if isinstance(part.get("functionCall"), dict)
            ]
            if not (search and calls) or searches >= MAX_SEARCHES_PER_MESSAGE:
                break
            answers = []
            for call in calls:  # every call needs a response, even past the limit
                found = None
                if searches < MAX_SEARCHES_PER_MESSAGE and call.get("name") == TOOL_NAME:
                    searches += 1
                    arguments = call.get("args")
                    query = arguments.get("query") if isinstance(arguments, dict) else None
                    found = await search.run(query)
                answer = {
                    "name": call.get("name"),
                    "response": {"result": found} if found else {"error": UNAVAILABLE},
                }
                if call.get("id"):
                    answer["id"] = call["id"]
                answers.append({"functionResponse": answer})
            # The model's content goes back unchanged: it carries thought signatures.
            contents.append({**content, "role": "model"})
            contents.append({"role": "user", "parts": answers})
            if searches >= MAX_SEARCHES_PER_MESSAGE:
                payload["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
        try:
            text = "".join(
                part["text"] for part in parts
                if isinstance(part.get("text"), str) and not part.get("thought")
            ).strip()
        except TypeError:
            raise ChatProviderError("The chat provider response had no usable reply") from None
        if not text:
            raise ChatProviderError("The chat provider returned an empty reply")
        return text

    async def _send(self, name: str, payload: dict) -> tuple[dict, list[dict]]:
        """One ``generateContent`` call: the model's content and its parts."""
        try:
            response = await self._client.post(
                f"{self._base_url}/v1beta/models/{name}:generateContent",
                headers=self._headers,
                json=payload,
            )
        except httpx.HTTPError as error:
            logger.warning("Gemini chat request failed: error=%s", type(error).__name__)
            raise ChatProviderError(
                "The chat provider could not be reached", transient=True
            ) from None
        if response.status_code >= 400:
            logger.warning("Gemini chat request rejected: status=%d", response.status_code)
            raise ChatProviderError(
                f"The chat provider returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            content = response.json()["candidates"][0]["content"]
            parts = content["parts"]
        except (ValueError, KeyError, IndexError, TypeError):
            # Includes blocked prompts, which carry no candidate or no content.
            raise ChatProviderError("The chat provider response had no usable reply") from None
        if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
            raise ChatProviderError("The chat provider response had no usable reply")
        return content, parts


def _search_function(search: SearchSession) -> dict:
    return {
        "name": TOOL_NAME,
        "description": search.tool_description,
        "parameters": {
            "type": "OBJECT",
            "properties": {"query": {"type": "STRING", "description": "The search query."}},
            "required": ["query"],
        },
    }
