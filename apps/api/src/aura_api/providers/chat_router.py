"""Chooses a chat provider for one request, with retry, fallback and a small circuit breaker.

Order: an explicitly requested provider, else Sarvam for Indian-language locales, else the server
default; then the remaining providers. Transient failures are retried when Claude or Gemini takes
part in routing; every other failure moves straight to the next provider.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence

from aura_api.providers.chat import ChatProvider, ChatProviderError, ChatTurn
from aura_api.providers.retry import with_retry
from aura_api.providers.search import SearchSession, needs_web_search
from aura_api.providers.speech.capabilities import INDIC_LANGUAGES, primary_language

logger = logging.getLogger("aura_api.chat.router")

FALLBACK_ORDER = ("gemini", "sarvam", "openai_compatible", "claude")
CLAUDE_FALLBACK_ORDER = ("sarvam", "gemini", "openai_compatible")  # behind a Claude default
_RETRY_ATTEMPTS = 3
_RETRYING_PROVIDERS = frozenset({"claude", "gemini"})


class ChatHealth:
    """Skips a provider for a while after repeated failures. Kept for the process lifetime."""

    def __init__(
        self,
        threshold: int = 3,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold = threshold
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    def healthy(self, name: str) -> bool:
        return self._open_until.get(name, 0.0) <= self._clock()

    def record(self, name: str, ok: bool) -> None:
        if ok:
            self._failures.pop(name, None)
            self._open_until.pop(name, None)
            return
        self._failures[name] = self._failures.get(name, 0) + 1
        if self._failures[name] >= self._threshold:
            self._open_until[name] = self._clock() + self._cooldown


def _name(provider: object) -> str:
    return getattr(provider, "provider_name", "unknown")


async def _with_search(
    provider: ChatProvider, options: dict, message: str, search: SearchSession
) -> dict:
    """Give a tool-capable provider the search session; put results in the prompt for others."""
    search.begin_attempt()
    if getattr(provider, "supports_web_search", False):
        return {**options, "search": search}
    block = await search.context_for(message, wanted=needs_web_search(message))
    if block is None:
        return options
    return {**options, "context": "\n".join(filter(None, (options.get("context"), block)))}


class ChatRouter:
    def __init__(
        self,
        default: ChatProvider,
        alternatives: Mapping[str, ChatProvider],
        allowed_models: Mapping[str, frozenset[str]],
        health: ChatHealth | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._default = default
        self._providers = {_name(default): default, **alternatives}
        self._allowed_models = allowed_models
        self._health = health or ChatHealth()
        self._sleep = sleep

    def plan(
        self, locale: str | None, requested: str | None, model: str | None
    ) -> list[tuple[ChatProvider, str | None]]:
        """The ``(provider, model override)`` attempts, in order."""
        requested = (requested or "").strip().lower()
        if requested in self._providers:
            head = requested
        elif primary_language(locale) in INDIC_LANGUAGES and "sarvam" in self._providers:
            head = "sarvam"
        else:
            head = _name(self._default)
        default = _name(self._default)
        fallbacks = CLAUDE_FALLBACK_ORDER if default == "claude" else FALLBACK_ORDER
        names = list(
            dict.fromkeys(
                name for name in (head, default, *fallbacks) if name in self._providers
            )
        )
        # Unhealthy providers go last; an explicit request keeps its place.
        keep = 1 if requested == head else 0
        names[keep:] = sorted(names[keep:], key=lambda name: not self._health.healthy(name))

        first = self._providers[names[0]]
        override = model if model in self._allowed_models.get(names[0], frozenset()) else None
        attempts = [(first, override)]
        if override and first is self._default:
            attempts.append((first, None))
        attempts += [(self._providers[name], None) for name in names[1:]]
        return attempts

    async def route(
        self,
        message: str,
        locale: str | None = None,
        history: Sequence[ChatTurn] = (),
        provider: str | None = None,
        model: str | None = None,
        context: str | None = None,
        search: SearchSession | None = None,
    ) -> tuple[str, str, str | None]:
        """Return ``(reply, provider name, model)`` for whichever attempt succeeded."""
        retries = _RETRY_ATTEMPTS if _RETRYING_PROVIDERS & self._providers.keys() else 1
        for chosen, override in self.plan(locale, provider, model):
            name = _name(chosen)
            options = {"model": override} if override else {}
            if context:  # extra system-prompt blocks: barge-in and the user's profile
                options["context"] = context

            async def call(chosen=chosen, options=options) -> str:
                if search is not None and _name(chosen) != "echo":
                    options = await _with_search(chosen, options, message, search)
                return await chosen.reply(message, locale, history, **options)

            try:
                content = await with_retry(call, attempts=retries, sleep=self._sleep)
            except Exception as error:
                self._health.record(name, ok=False)
                logger.warning(
                    "Chat provider failed: provider=%s error=%s status=%s",
                    name,
                    type(error).__name__,
                    getattr(error, "status_code", None) or "-",
                )
                continue
            self._health.record(name, ok=True)
            return content, name, override or getattr(chosen, "model_name", None)
        raise ChatProviderError("No chat provider could reply")
