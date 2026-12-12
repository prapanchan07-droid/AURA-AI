"""Sarvam-105B chat adapter (OpenAI-compatible chat completions) behind ``ChatProvider``.

Uses the shared ``SARVAM_API_KEY``. The key is sent only in request headers and is never
logged or included in an exception message, and neither are response bodies or user text.
"""

import logging
import re
from collections.abc import Sequence

import httpx

from aura_api.providers.chat import ChatProviderError, ChatTurn, build_adaptation_block

logger = logging.getLogger("aura_api.chat.sarvam")

DEFAULT_BASE_URL = "https://api.sarvam.ai/v2"
DEFAULT_MODEL = "sarvam-105b"
DEFAULT_MAX_TOKENS = 3000  # reasoning tokens count toward this; Sarvam's lowest plan cap is 4096
MAX_HISTORY_TURNS = 40  # Sarvam recommends trimming long conversations
REASONING_EFFORTS = ("low", "medium", "high", "off")

_LOCALE_HINT = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$")
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

SYSTEM_PROMPT = (
    "You are AURA, a thoughtful personal AI assistant that talks with people in English, "
    "Tamil, Telugu, Kannada and Malayalam, and in natural mixtures of these with English "
    "(for example Tamil and English together, often called Tanglish).\n"
    "Language rules:\n"
    "- Reply in the language the user used in their latest message. Do not translate the "
    "conversation into English unless the user asks you to.\n"
    "- If the user mixes languages, mirror that natural mix. Write Indic words in their own "
    "script and English words in Latin letters.\n"
    "- Text written in Latin letters is not necessarily English. Romanized Tamil, Telugu, "
    "Kannada or Malayalam (for example 'epdi irukka') is that Indic language: understand it "
    "as such and answer in the same language and style.\n"
    "- If the user changes language mid-conversation, follow the change in your next reply.\n"
    "- The conversation may come from speech recognition, so minor transcription errors are "
    "possible; use context to understand what was meant.\n"
    "Style: be clear, direct and conversational. Show your work for reasoning questions. "
    "Put code in fenced code blocks."
)


def build_system_prompt(locale_hint: str | None) -> str:
    """The multilingual system prompt, plus a clearly-labelled optional language hint."""
    if locale_hint and _LOCALE_HINT.match(locale_hint.strip()):
        return (
            f"{SYSTEM_PROMPT}\n"
            f"Hint: speech recognition tagged the latest message as '{locale_hint.strip()}'. "
            "This is only a hint; the actual words of the message take precedence."
        )
    return SYSTEM_PROMPT


class SarvamChatProvider:
    provider_name = "sarvam"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        reasoning_effort: str = "low",
        max_tokens: int = DEFAULT_MAX_TOKENS,
        timeout_seconds: float = 60,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if reasoning_effort not in REASONING_EFFORTS:
            raise ValueError(f"reasoning_effort must be one of {', '.join(REASONING_EFFORTS)}")
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._reasoning_effort = reasoning_effort
        self._max_tokens = max_tokens
        # Both header styles are documented by Sarvam (v2 also accepts Bearer); sending both
        # keeps the adapter working if the base URL is switched between API versions.
        self._headers = {"api-subscription-key": api_key, "Authorization": f"Bearer {api_key}"}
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
    ) -> str:
        system = build_system_prompt(locale)
        # Built from the whole history, so preferences survive the trimming below.
        adaptation = build_adaptation_block(message, history)
        if adaptation:
            system = f"{system}\n{adaptation}"
        if context:
            system = f"{system}\n{context}"
        model = model or self._model
        messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        messages.extend(
            {"role": turn.role, "content": turn.content} for turn in history[-MAX_HISTORY_TURNS:]
        )
        messages.append({"role": "user", "content": message})

        reasoning: str | None = None if self._reasoning_effort == "off" else self._reasoning_effort
        content, finish_reason = await self._complete(messages, reasoning, model)
        if not content and finish_reason == "length" and reasoning is not None:
            # Reasoning used the whole token budget. Retry once with reasoning switched off.
            logger.warning("Sarvam reply was empty after reasoning; retrying without reasoning")
            content, finish_reason = await self._complete(messages, None, model)
        if not content:
            logger.warning("Sarvam returned an empty reply: finish_reason=%s", finish_reason)
            raise ChatProviderError("The chat provider returned an empty reply")
        return content

    async def _complete(
        self, messages: list[dict[str, str]], reasoning_effort: str | None, model: str
    ) -> tuple[str, str | None]:
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": self._max_tokens,
            "reasoning_effort": reasoning_effort,  # null switches reasoning off
        }
        try:
            response = await self._client.post(
                f"{self._base_url}/chat/completions", headers=self._headers, json=payload
            )
        except httpx.HTTPError as error:
            logger.warning("Sarvam chat request failed: error=%s", type(error).__name__)
            raise ChatProviderError(
                "The chat provider could not be reached", transient=True
            ) from None
        if response.status_code >= 400:
            request_id = re.sub(r"[^A-Za-z0-9._-]", "", response.headers.get("x-request-id", ""))
            logger.warning(
                "Sarvam chat request rejected: status=%d request_id=%s",
                response.status_code,
                request_id[:100] or "-",
            )
            raise ChatProviderError(
                f"The chat provider returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            choice = response.json()["choices"][0]
            content = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ChatProviderError("The chat provider response was malformed") from None
        finish_reason = choice.get("finish_reason")
        text = _THINK_BLOCK.sub("", content).strip() if isinstance(content, str) else ""
        return text, finish_reason if isinstance(finish_reason, str) else None
