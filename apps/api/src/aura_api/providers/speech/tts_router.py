"""Retry and failover across REST speech providers: synthesis and batch recognition.

Indian-language locales try Sarvam first, other locales ElevenLabs first; an explicit provider
preference goes to the front. Each provider gets a bounded retry for transient failures, and any
failure moves to the next one.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from aura_api.providers.retry import with_retry
from aura_api.providers.speech.asr import SpeechRecognitionRequest, SpeechRecognitionResult
from aura_api.providers.speech.capabilities import INDIC_LANGUAGES, primary_language
from aura_api.providers.speech.openai import SpeechProviderError
from aura_api.providers.speech.tts import SpeechSynthesisRequest, SpeechSynthesisResult

logger = logging.getLogger("aura_api.speech.failover")

_INDIC_ORDER = ("sarvam", "elevenlabs", "openai")
_OTHER_ORDER = ("elevenlabs", "sarvam", "openai")


class _FailoverRouter:
    provider_name = "router"

    def __init__(
        self,
        providers: Mapping[str, Any],
        attempts: int = 2,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not providers:
            raise ValueError("at least one speech provider is required")
        self.providers = dict(providers)
        self._attempts = attempts
        self._sleep = sleep

    def order(self, locale: str | None, preferred: str | None = None) -> list[str]:
        """Eligible provider names for ``locale``, best first."""
        language = primary_language(locale)
        base = _INDIC_ORDER if language is None or language in INDIC_LANGUAGES else _OTHER_ORDER
        preferred = (preferred or "").strip().lower()
        names = dict.fromkeys((preferred, *base))
        return [
            name for name in names
            if name in self.providers
            # An adapter without supports_locale accepts every locale.
            and getattr(self.providers[name], "supports_locale", lambda _: True)(locale)
        ]

    def describe(self) -> dict[str, object]:
        """Names only, for the status endpoint."""
        return {"strategy": "locale_aware", "order": self.order(None)}

    async def close(self) -> None:
        for provider in self.providers.values():
            close = getattr(provider, "close", None)
            if close is not None:
                await close()

    async def _run(
        self, operation: str, locale: str | None, preferred: str | None, method: str, request: Any
    ) -> Any:
        failure: Exception | None = None
        for name in self.order(locale, preferred):
            call = getattr(self.providers[name], method)
            try:
                return await with_retry(
                    lambda call=call: call(request),
                    attempts=self._attempts,
                    budget_seconds=20,
                    sleep=self._sleep,
                )
            except Exception as error:
                failure = error
                logger.warning(
                    "Speech %s failed over: provider=%s error=%s status=%s",
                    operation,
                    name,
                    type(error).__name__,
                    getattr(error, "status_code", None) or "-",
                )
        if failure is None:
            raise SpeechProviderError("No speech provider supports this language")
        raise failure


class TtsRouter(_FailoverRouter):
    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        return await self._run(
            "synthesis", request.locale, request.provider, "synthesize", request
        )


class SttRouter(_FailoverRouter):
    async def transcribe(self, request: SpeechRecognitionRequest) -> SpeechRecognitionResult:
        return await self._run(
            "recognition", request.locale, request.provider, "transcribe", request
        )
