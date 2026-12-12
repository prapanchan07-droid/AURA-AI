"""Gemini chat request shape and sanitization tests; all upstream calls are mocked."""

import json
import unittest

import httpx

from aura_api.providers.chat import ChatProviderError, ChatTurn
from aura_api.providers.gemini_chat import GeminiChatProvider

API_KEY = "gemini-test-secret"
TRANSCRIPT = "private transcript marker"


class GeminiChatProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_contains_system_prompt_adaptation_and_history(self) -> None:
        requests: list[httpx.Request] = []

        def upstream(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": "thought", "thought": True}, {"text": "A helpful reply."}]}}
                    ]
                },
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        provider = GeminiChatProvider(
            API_KEY, model="models/gemini-test", base_url="https://gemini.test/", client=client,
            max_output_tokens=777,
        )
        history = [
            ChatTurn("assistant", "orphan assistant turn"),
            ChatTurn("user", "Please keep answers brief."),
            ChatTurn("assistant", "Of course."),
        ]

        result = await provider.reply("Summarize gravity.", "ta-IN", history)
        request = requests[0]
        body = json.loads(request.content)
        system = body["systemInstruction"]["parts"][0]["text"]
        self.assertEqual(result, "A helpful reply.")
        self.assertEqual(str(request.url), "https://gemini.test/v1beta/models/gemini-test:generateContent")
        self.assertEqual(request.headers["x-goog-api-key"], API_KEY)
        self.assertNotIn(API_KEY, str(request.url))
        self.assertIn("'ta-IN'", system)
        self.assertIn("The user asked for brief answers", system)
        self.assertEqual(
            body["contents"],
            [
                {"role": "user", "parts": [{"text": "Please keep answers brief."}]},
                {"role": "model", "parts": [{"text": "Of course."}]},
                {"role": "user", "parts": [{"text": "Summarize gravity."}]},
            ],
        )
        self.assertEqual(body["generationConfig"], {"maxOutputTokens": 777})
        await client.aclose()

    async def test_http_and_transport_errors_are_sanitized(self) -> None:
        secrets = (API_KEY, "postgresql://db-user:db-pass@host/aura", TRANSCRIPT)
        for error_response in (httpx.Response(401, text=" ".join(secrets)),
                               httpx.Response(500, text=" ".join(secrets))):
            client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: error_response))
            provider = GeminiChatProvider(API_KEY, client=client)
            with self.assertLogs("aura_api.chat.gemini", level="WARNING") as logs:
                with self.assertRaises(ChatProviderError) as raised:
                    await provider.reply("hello")
            captured = str(raised.exception) + "\n".join(logs.output)
            for secret in secrets:
                self.assertNotIn(secret, captured)
            await client.aclose()

        def disconnected(_: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(" ".join(secrets))

        client = httpx.AsyncClient(transport=httpx.MockTransport(disconnected))
        provider = GeminiChatProvider(API_KEY, client=client)
        with self.assertLogs("aura_api.chat.gemini", level="WARNING") as logs:
            with self.assertRaises(ChatProviderError) as raised:
                await provider.reply(TRANSCRIPT)
        self.assertTrue(raised.exception.transient)
        captured = str(raised.exception) + "\n".join(logs.output)
        for secret in secrets:
            self.assertNotIn(secret, captured)
        await client.aclose()


if __name__ == "__main__":
    unittest.main()
