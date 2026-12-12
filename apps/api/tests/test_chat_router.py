"""Retry and bidirectional failover tests for chat providers."""

import unittest

from aura_api.providers.chat import ChatProviderError, ChatTurn
from aura_api.providers.chat_router import ChatRouter


class FakeChatProvider:
    def __init__(self, name: str, outcome: str | Exception, model: str) -> None:
        self.provider_name = name
        self.model_name = model
        self.outcome = outcome
        self.calls: list[tuple[str, str | None, tuple[ChatTurn, ...]]] = []

    async def reply(self, message, locale=None, history=(), **kwargs):
        self.calls.append((message, locale, tuple(history)))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


async def no_wait(_: float) -> None:
    return None


class ChatRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_transient_provider_error_then_returns_success(self) -> None:
        gemini = FakeChatProvider(
            "gemini", ChatProviderError("busy", status_code=503), "gemini-model"
        )
        calls = 0

        async def transient_twice_then_success(message, locale=None, history=(), **kwargs):
            nonlocal calls
            calls += 1
            if calls < 3:
                raise ChatProviderError("busy", status_code=503)
            return "recovered"

        gemini.reply = transient_twice_then_success
        router = ChatRouter(gemini, {}, {}, sleep=no_wait)

        result = await router.route("Hi")

        self.assertEqual(result, ("recovered", "gemini", "gemini-model"))
        self.assertEqual(calls, 3)

    async def test_gemini_falls_back_to_sarvam_with_full_history(self) -> None:
        history = [ChatTurn("user", "Please be concise."), ChatTurn("assistant", "Understood.")]
        gemini = FakeChatProvider("gemini", ChatProviderError("rejected", 401), "g-model")
        sarvam = FakeChatProvider("sarvam", "Sarvam reply", "s-model")
        router = ChatRouter(gemini, {"sarvam": sarvam}, {}, sleep=no_wait)

        result = await router.route("Continue", "en-IN", history)

        self.assertEqual(result, ("Sarvam reply", "sarvam", "s-model"))
        self.assertEqual(gemini.calls, [("Continue", "en-IN", tuple(history))])
        self.assertEqual(sarvam.calls, [("Continue", "en-IN", tuple(history))])

    async def test_sarvam_falls_back_to_gemini_with_full_history(self) -> None:
        history = [ChatTurn("user", "What is next?"), ChatTurn("assistant", "A plan.")]
        sarvam = FakeChatProvider("sarvam", ChatProviderError("rejected", 401), "s-model")
        gemini = FakeChatProvider("gemini", "Gemini reply", "g-model")
        router = ChatRouter(sarvam, {"gemini": gemini}, {}, sleep=no_wait)

        result = await router.route("Continue", "ta-IN", history)

        self.assertEqual(result, ("Gemini reply", "gemini", "g-model"))
        self.assertEqual(sarvam.calls, [("Continue", "ta-IN", tuple(history))])
        self.assertEqual(gemini.calls, [("Continue", "ta-IN", tuple(history))])


if __name__ == "__main__":
    unittest.main()
