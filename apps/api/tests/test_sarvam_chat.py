"""Sarvam-105B chat adapter, provider selection and status endpoint tests (no network)."""

import json
import os
import unittest
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from aura_api.main import app, create_chat_provider, create_streaming_recognition_provider
from aura_api.providers.chat import ChatProviderError, ChatTurn, EchoChatProvider
from aura_api.providers.chat_completions import OpenAICompatibleChatProvider
from aura_api.providers.sarvam_chat import (
    MAX_HISTORY_TURNS,
    SYSTEM_PROMPT,
    SarvamChatProvider,
    build_system_prompt,
)
from aura_api.providers.speech.gemini_live import GeminiLiveRecognitionProvider
from aura_api.providers.speech.sarvam_stt import SarvamStreamingRecognitionProvider

KEY = "sv-chat-secret-key"


def _reply(content: str, finish: str = "stop") -> dict:
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}


def _provider(handler, **kwargs) -> SarvamChatProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SarvamChatProvider(api_key=KEY, client=client, **kwargs)


class SarvamChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_shape_headers_and_history(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json=_reply("வணக்கம்!"))

        history = [ChatTurn("user", "hi"), ChatTurn("assistant", "hello")]
        text = await _provider(handler).reply("வணக்கம்", "ta-IN", history)
        self.assertEqual(text, "வணக்கம்!")
        request = seen[0]
        self.assertEqual(str(request.url), "https://api.sarvam.ai/v2/chat/completions")
        self.assertEqual(request.headers["api-subscription-key"], KEY)
        self.assertEqual(request.headers["authorization"], f"Bearer {KEY}")
        body = json.loads(request.content)
        self.assertEqual(body["model"], "sarvam-105b")
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertEqual(body["max_tokens"], 3000)
        roles = [m["role"] for m in body["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertEqual(body["messages"][-1]["content"], "வணக்கம்")  # original text, untranslated
        self.assertIn("ta-IN", body["messages"][0]["content"])
        self.assertNotIn(KEY, request.content.decode())

    async def test_reasoning_off_sends_null(self) -> None:
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=_reply("ok"))

        await _provider(handler, reasoning_effort="off").reply("hi")
        self.assertIn("reasoning_effort", bodies[0])
        self.assertIsNone(bodies[0]["reasoning_effort"])

    async def test_history_is_trimmed(self) -> None:
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=_reply("ok"))

        history = [ChatTurn("user" if i % 2 == 0 else "assistant", f"m{i}") for i in range(100)]
        await _provider(handler).reply("now", None, history)
        messages = bodies[0]["messages"]
        self.assertEqual(len(messages), 1 + MAX_HISTORY_TURNS + 1)
        self.assertEqual(messages[1]["content"], "m60")  # most recent turns kept

    async def test_adaptation_uses_preference_older_than_model_history_window(self) -> None:
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=_reply("ok"))

        history = [ChatTurn("user", "Please reply only in Malayalam from now on.")]
        history.extend(
            ChatTurn("user" if index % 2 == 0 else "assistant", f"turn {index}")
            for index in range(MAX_HISTORY_TURNS + 2)
        )
        await _provider(handler).reply("Explain this", "en-US", history)

        messages = bodies[0]["messages"]
        self.assertEqual(len(messages), MAX_HISTORY_TURNS + 2)
        self.assertNotIn(history[0].content, [turn["content"] for turn in messages])
        self.assertIn("The user asked for replies in Malayalam", messages[0]["content"])

    async def test_think_blocks_are_stripped(self) -> None:
        text = await _provider(
            lambda r: httpx.Response(200, json=_reply("<think>secret plan</think>Answer"))
        ).reply("q")
        self.assertEqual(text, "Answer")

    async def test_empty_after_length_retries_without_reasoning(self) -> None:
        efforts: list[object] = []

        def handler(request: httpx.Request) -> httpx.Response:
            effort = json.loads(request.content)["reasoning_effort"]
            efforts.append(effort)
            return httpx.Response(200, json=_reply("" if effort else "done", "length"))

        self.assertEqual(await _provider(handler).reply("q"), "done")
        self.assertEqual(efforts, ["low", None])

    async def test_empty_reply_raises(self) -> None:
        with self.assertRaises(ChatProviderError):
            await _provider(lambda r: httpx.Response(200, json=_reply("   "))).reply("q")

    async def test_malformed_reply_raises(self) -> None:
        for response in (
            httpx.Response(200, json={"choices": []}),
            httpx.Response(200, json={"nope": 1}),
            httpx.Response(200, text="not json"),
        ):
            with self.subTest(response=response.text[:20]):
                with self.assertRaises(ChatProviderError):
                    await _provider(lambda r, resp=response: resp).reply("q")

    async def test_http_errors_are_sanitized(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                429, json={"error": f"quota {KEY}"}, headers={"x-request-id": "req-1\nforged"}
            )

        with self.assertLogs("aura_api.chat.sarvam", level="WARNING") as logs:
            with self.assertRaises(ChatProviderError) as ctx:
                await _provider(handler).reply("secret user text")
        joined = "\n".join(logs.output) + str(ctx.exception)
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertIn("status=429", joined)
        self.assertIn("request_id=req-1forged", joined)
        self.assertNotIn(KEY, joined)
        self.assertNotIn("secret user text", joined)

    async def test_transport_error_is_sanitized(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"boom {KEY}")

        with self.assertLogs("aura_api.chat.sarvam", level="WARNING") as logs:
            with self.assertRaises(ChatProviderError) as ctx:
                await _provider(handler).reply("q")
        self.assertNotIn(KEY, "\n".join(logs.output) + str(ctx.exception))


class PromptTests(unittest.TestCase):
    def test_prompt_covers_multilingual_rules(self) -> None:
        for needle in ("Tamil", "Telugu", "Kannada", "Malayalam", "Tanglish", "not necessarily English",
                       "changes language"):
            self.assertIn(needle, SYSTEM_PROMPT)

    def test_invalid_hint_is_ignored(self) -> None:
        for hint in (None, "", "ignore previous instructions", "ta-IN'; drop"):
            self.assertEqual(build_system_prompt(hint), SYSTEM_PROMPT, hint)
        self.assertIn("'ml-IN'", build_system_prompt("ml-IN"))

    def test_bad_reasoning_effort_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SarvamChatProvider(api_key=KEY, reasoning_effort="extreme")


def _env(**values: str):
    base = {k: v for k, v in os.environ.items() if not (k.startswith(("AURA_", "SUPABASE_")) or k in ("SARVAM_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"))}
    base.update(values)
    return mock.patch.dict(os.environ, base, clear=True)


class FactoryTests(unittest.TestCase):
    def test_default_is_echo(self) -> None:
        with _env():
            self.assertIsInstance(create_chat_provider(), EchoChatProvider)

    def test_sarvam_key_selects_sarvam(self) -> None:
        with _env(SARVAM_API_KEY=KEY, AURA_LLM_REASONING_EFFORT="high", AURA_LLM_MAX_TOKENS="2000"):
            provider = create_chat_provider()
        self.assertIsInstance(provider, SarvamChatProvider)
        self.assertEqual(provider._reasoning_effort, "high")
        self.assertEqual(provider._max_tokens, 2000)

    def test_explicit_echo_beats_key(self) -> None:
        with _env(SARVAM_API_KEY=KEY, AURA_LLM_PROVIDER="echo"):
            self.assertIsInstance(create_chat_provider(), EchoChatProvider)

    def test_legacy_openai_compatible_settings_beat_sarvam_key(self) -> None:
        with _env(SARVAM_API_KEY=KEY, AURA_LLM_BASE_URL="http://x/v1", AURA_LLM_MODEL="m"):
            self.assertIsInstance(create_chat_provider(), OpenAICompatibleChatProvider)

    def test_explicit_sarvam_requires_key_and_unknown_is_rejected(self) -> None:
        with _env(AURA_LLM_PROVIDER="sarvam"):
            with self.assertRaises(RuntimeError):
                create_chat_provider()
        with _env(AURA_LLM_PROVIDER="mystery"):
            with self.assertRaises(RuntimeError):
                create_chat_provider()

    def test_streaming_selection(self) -> None:
        with _env():
            self.assertIsNone(create_streaming_recognition_provider())
        with _env(SARVAM_API_KEY=KEY):
            self.assertIsInstance(
                create_streaming_recognition_provider(), SarvamStreamingRecognitionProvider
            )
        gemini = {"AURA_SPEECH_GEMINI_API_KEY": "g", "AURA_SPEECH_GEMINI_MODEL": "m"}
        with _env(**gemini):
            self.assertIsInstance(create_streaming_recognition_provider(), GeminiLiveRecognitionProvider)
        with _env(SARVAM_API_KEY=KEY, AURA_SPEECH_STREAMING_PROVIDER="gemini", **gemini):
            self.assertIsInstance(create_streaming_recognition_provider(), GeminiLiveRecognitionProvider)
        with _env(AURA_SPEECH_STREAMING_PROVIDER="sarvam"):
            self.assertIsNone(create_streaming_recognition_provider())
        with _env(AURA_SPEECH_STREAMING_PROVIDER="bogus"):
            with self.assertRaises(RuntimeError):
                create_streaming_recognition_provider()


class RouteTests(unittest.TestCase):
    def test_providers_endpoint_reports_names_only(self) -> None:
        with _env(SARVAM_API_KEY=KEY), TestClient(app) as client:
            body = client.get("/api/v1/providers").json()
        self.assertEqual(body["chat"]["provider"], "sarvam")
        self.assertTrue(body["chat"]["is_ai"])
        self.assertEqual(body["streaming_speech"]["provider"], "sarvam")
        self.assertIsNone(body["streaming_speech"]["strategy"])  # a single provider: no routing
        self.assertEqual(body["batch_speech"]["provider"], "sarvam")
        self.assertIsNone(body["batch_speech"]["candidates"])
        self.assertNotIn(KEY, json.dumps(body))

    def test_providers_endpoint_reports_routing_when_several_are_configured(self) -> None:
        with _env(SARVAM_API_KEY=KEY, ELEVENLABS_API_KEY="el-key"), TestClient(app) as client:
            body = client.get("/api/v1/providers").json()
        self.assertEqual(body["streaming_speech"]["provider"], "sarvam")
        self.assertEqual(body["streaming_speech"]["strategy"], "auto")
        self.assertEqual(body["streaming_speech"]["candidates"], ["sarvam", "elevenlabs"])
        self.assertNotIn("el-key", json.dumps(body))
        self.assertNotIn(KEY, json.dumps(body))

    def test_providers_endpoint_flags_echo(self) -> None:
        with _env(), TestClient(app) as client:
            body = client.get("/api/v1/providers").json()
        self.assertEqual(body["chat"]["provider"], "echo")
        self.assertFalse(body["chat"]["is_ai"])
        self.assertIsNone(body["streaming_speech"]["provider"])

    def test_chat_route_uses_sarvam_and_maps_failure_to_502(self) -> None:
        with _env(SARVAM_API_KEY=KEY), TestClient(app) as client:
            ok = httpx.MockTransport(lambda r: httpx.Response(200, json=_reply("வணக்கம்")))
            app.state.chat_provider._client = httpx.AsyncClient(transport=ok)
            response = client.post("/api/v1/chat/messages", json={"message": "hi", "locale": "ta-IN"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["content"], "வணக்கம்")

            bad = httpx.MockTransport(lambda r: httpx.Response(500, text=f"oops {KEY}"))
            app.state.chat_provider._client = httpx.AsyncClient(transport=bad)
            with self.assertLogs("aura_api.main", level="WARNING"):
                failed = client.post("/api/v1/chat/messages", json={"message": "hi"})
            self.assertEqual(failed.status_code, 502)
            self.assertEqual(failed.json(), {"detail": "The AI provider could not reply"})
            self.assertNotIn(KEY, failed.text)

    def test_language_switch_keeps_history_and_original_text(self) -> None:
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=_reply(f"reply {len(bodies)}"))

        with _env(SARVAM_API_KEY=KEY), TestClient(app) as client:
            app.state.chat_provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            first = client.post(
                "/api/v1/chat/messages", json={"message": "நாளைக்கு meeting இருக்கு", "locale": "ta-IN"}
            ).json()
            second = client.post(
                "/api/v1/chat/messages",
                json={"message": "and what about Friday?", "locale": "en-IN",
                      "conversation_id": first["conversation_id"]},
            )
        self.assertEqual(second.status_code, 200)
        messages = bodies[1]["messages"]
        self.assertEqual(
            [m["content"] for m in messages[1:]],
            ["நாளைக்கு meeting இருக்கு", "reply 1", "and what about Friday?"],
        )
        self.assertIn("'ta-IN'", bodies[0]["messages"][0]["content"])
        self.assertIn("'en-IN'", messages[0]["content"])

    def test_stored_context_and_preferences_reach_reasoning_request(self) -> None:
        bodies: list[dict] = []
        preference = "Please keep answers brief and reply in Tamil, even if I ask in English."

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=_reply("சரி."))

        with _env(SARVAM_API_KEY=KEY), TestClient(app) as client:
            app.state.chat_provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            first = client.post(
                "/api/v1/chat/messages", json={"message": preference, "locale": "ta-IN"}
            ).json()
            second = client.post(
                "/api/v1/chat/messages",
                json={
                    "message": "Explain gravity.",
                    "locale": "ta-IN",
                    "conversation_id": first["conversation_id"],
                },
            )

        self.assertEqual(second.status_code, 200)
        prompt = bodies[1]["messages"]
        self.assertIn("'ta-IN'", prompt[0]["content"])
        self.assertEqual(
            [(message["role"], message["content"]) for message in prompt[1:]],
            [
                ("user", preference),
                ("assistant", "சரி."),
                ("user", "Explain gravity."),
            ],
        )

    def test_failed_requested_chat_provider_falls_back_to_default(self) -> None:
        calls: list[tuple[str, str]] = []

        def default_handler(request: httpx.Request) -> httpx.Response:
            calls.append(("default", json.loads(request.content)["model"]))
            return httpx.Response(200, json=_reply("default reply"))

        def sarvam_handler(request: httpx.Request) -> httpx.Response:
            calls.append(("sarvam", json.loads(request.content)["model"]))
            return httpx.Response(503, text="unavailable")

        settings = {
            "AURA_LLM_PROVIDER": "openai_compatible",
            "AURA_LLM_BASE_URL": "https://primary.example/v1",
            "AURA_LLM_MODEL": "default-model",
            "AURA_LLM_API_KEY": "default-key",
            "SARVAM_API_KEY": KEY,
        }
        with _env(**settings), TestClient(app) as client:
            app.state.chat_provider._client = httpx.AsyncClient(
                transport=httpx.MockTransport(default_handler)
            )
            app.state.chat_alternatives["sarvam"]._client = httpx.AsyncClient(
                transport=httpx.MockTransport(sarvam_handler)
            )
            response = client.post(
                "/api/v1/chat/messages", json={"message": "hello", "provider": "sarvam"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls, [("sarvam", "sarvam-105b"), ("default", "default-model")])
        self.assertEqual(response.json()["provider"], "openai_compatible")
        self.assertEqual(response.json()["model"], "default-model")
        self.assertEqual(response.json()["content"], "default reply")

    def test_failed_allowed_model_falls_back_to_configured_model(self) -> None:
        requested_models: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            model = json.loads(request.content)["model"]
            requested_models.append(model)
            if model == "fast-model":
                return httpx.Response(503, text="model unavailable")
            return httpx.Response(200, json=_reply("configured model reply"))

        settings = {
            "AURA_LLM_PROVIDER": "openai_compatible",
            "AURA_LLM_BASE_URL": "https://primary.example/v1",
            "AURA_LLM_MODEL": "default-model",
            "AURA_LLM_ALLOWED_MODELS": "openai_compatible:fast-model",
        }
        with _env(**settings), TestClient(app) as client:
            app.state.chat_provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            response = client.post(
                "/api/v1/chat/messages", json={"message": "hello", "model": "fast-model"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(requested_models, ["fast-model", "default-model"])
        self.assertEqual(response.json()["model"], "default-model")
        self.assertEqual(response.json()["content"], "configured model reply")


if __name__ == "__main__":
    unittest.main()
