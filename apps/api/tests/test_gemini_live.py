"""Gemini Live adapter tests against a local fake WebSocket server (no network, no real key)."""

import asyncio
import base64
import json
import unittest
from collections.abc import Awaitable, Callable

from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from aura_api.providers.speech.gemini_live import (
    GeminiLiveRecognitionProvider,
    parse_server_message,
    resolve_language_code,
)
from aura_api.providers.speech.streaming import StreamingProviderError

KEY = "gm-test-secret-key"


class FakeGemini:
    """Records client messages and plays a scripted server flow."""

    def __init__(self, script: Callable[[ServerConnection, "FakeGemini"], Awaitable[None]]):
        self.script = script
        self.received: list[object] = []
        self.path = ""

    async def handler(self, connection: ServerConnection) -> None:
        self.path = connection.request.path if connection.request else ""
        await self.script(connection, self)

    async def collect_until_end(self, connection: ServerConnection) -> None:
        async for raw in connection:
            message = json.loads(raw)
            self.received.append(message)
            if message.get("realtimeInput", {}).get("audioStreamEnd"):
                return


class GeminiLiveTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, fake: FakeGemini, **provider_kwargs: object):
        server = await serve(fake.handler, "127.0.0.1", 0)
        self.addAsyncCleanup(self._close_server, server)
        port = next(iter(server.sockets)).getsockname()[1]
        return GeminiLiveRecognitionProvider(
            api_key=KEY,
            model="gemini-3.5-transcribe-live",
            base_url=f"ws://127.0.0.1:{port}",
            end_grace_seconds=0.5,
            **provider_kwargs,
        )

    @staticmethod
    async def _close_server(server) -> None:
        server.close()
        await server.wait_closed()

    async def test_setup_audio_frames_and_interim_final_mapping(self) -> None:
        async def script(connection: ServerConnection, fake: FakeGemini) -> None:
            fake.received.append(json.loads(await connection.recv()))  # setup
            fake.received.append(json.loads(await connection.recv()))  # audio
            await connection.send(
                json.dumps({"serverContent": {"interimInputTranscription": {"text": "hel"}}})
            )
            await connection.send(json.dumps({"setupComplete": {}}))  # ignored if present
            await connection.send(
                json.dumps({"serverContent": {"inputTranscription": {"text": " hello there "}}})
            )
            await fake.collect_until_end(connection)

        fake = FakeGemini(script)
        provider = await self._run(fake)
        session = await provider.open_session("en-US")
        await session.send_audio(b"\x01\x02\x03\x04")
        events = []
        async for event in session.events():
            events.append((event.kind, event.text))
            if event.kind == "final":
                await session.end_audio()
        await session.close()

        setup, audio = fake.received[0], fake.received[1]
        self.assertEqual(setup["setup"]["model"], "models/gemini-3.5-transcribe-live")
        self.assertEqual(setup["setup"]["generationConfig"], {"responseModalities": ["TEXT"]})
        self.assertEqual(setup["setup"]["inputAudioTranscription"], {"languageCodes": ["en-US"]})
        self.assertEqual(audio["realtimeInput"]["audio"]["mimeType"], "audio/pcm;rate=16000")
        self.assertEqual(
            base64.b64decode(audio["realtimeInput"]["audio"]["data"]), b"\x01\x02\x03\x04"
        )
        self.assertEqual(events, [("interim", "hel"), ("final", "hello there")])
        self.assertIn("key=" + KEY, fake.path)
        self.assertTrue(
            any(m.get("realtimeInput", {}).get("audioStreamEnd") for m in fake.received)
        )

    async def test_auto_detect_sends_empty_language_codes(self) -> None:
        async def script(connection: ServerConnection, fake: FakeGemini) -> None:
            fake.received.append(json.loads(await connection.recv()))
            await asyncio.sleep(0.2)

        fake = FakeGemini(script)
        session = await (await self._run(fake)).open_session(None)
        await asyncio.sleep(0.1)
        await session.close()
        self.assertEqual(
            fake.received[0]["setup"]["inputAudioTranscription"], {"languageCodes": []}
        )

    async def test_end_audio_then_grace_timeout_ends_iteration(self) -> None:
        async def script(connection: ServerConnection, fake: FakeGemini) -> None:
            await fake.collect_until_end(connection)
            await asyncio.sleep(5)  # server stays silent; the grace timeout must end events()

        fake = FakeGemini(script)
        session = await (await self._run(fake)).open_session("en-US")
        await session.end_audio()
        events = [e async for e in session.events()]
        await session.close()
        self.assertEqual(events, [])

    async def test_unexpected_close_raises_sanitized_error_without_key(self) -> None:
        async def script(connection: ServerConnection, fake: FakeGemini) -> None:
            await connection.recv()
            await connection.close(code=1011, reason=f"boom {KEY}")

        fake = FakeGemini(script)
        session = await (await self._run(fake)).open_session("en-US")
        with self.assertLogs("aura_api.speech.gemini", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                async for _ in session.events():
                    pass
        await session.close()
        self.assertNotIn(KEY, str(ctx.exception))
        self.assertNotIn(KEY, "\n".join(logs.output))
        self.assertIn("code=1011", "\n".join(logs.output))

    async def test_connect_rejection_hides_key(self) -> None:
        async def reject(connection, request: Request) -> Response:
            return connection.respond(403, f"denied {KEY}\n")

        server = await serve(lambda c: asyncio.sleep(0), "127.0.0.1", 0, process_request=reject)
        self.addAsyncCleanup(self._close_server, server)
        port = next(iter(server.sockets)).getsockname()[1]
        provider = GeminiLiveRecognitionProvider(KEY, "m", base_url=f"ws://127.0.0.1:{port}")
        with self.assertLogs("aura_api.speech.gemini", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                await provider.open_session("en-US")
        self.assertNotIn(KEY, str(ctx.exception))
        self.assertNotIn(KEY, "\n".join(logs.output))
        self.assertIn("code=403", "\n".join(logs.output))

    async def test_connection_refused_is_sanitized(self) -> None:
        provider = GeminiLiveRecognitionProvider(KEY, "m", base_url="ws://127.0.0.1:1")
        with self.assertLogs("aura_api.speech.gemini", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                await provider.open_session(None)
        self.assertNotIn(KEY, str(ctx.exception) + "\n".join(logs.output))

    async def test_transport_debug_logging_never_contains_key(self) -> None:
        async def script(connection: ServerConnection, fake: FakeGemini) -> None:
            await connection.recv()

        fake = FakeGemini(script)
        # Even with DEBUG explicitly enabled on the transport logger, the key is redacted.
        with self.assertLogs("aura_api.speech.gemini.transport", level="DEBUG") as logs:
            session = await (await self._run(fake)).open_session(None)
            await session.close()
        joined = chr(10).join(logs.output)
        self.assertIn("key=REDACTED", joined)
        self.assertNotIn(KEY, joined)


class PureFunctionTests(unittest.TestCase):
    def test_language_resolution(self) -> None:
        self.assertEqual(resolve_language_code("en-US"), "en-US")
        self.assertEqual(resolve_language_code("EN-us"), "en-US")
        self.assertEqual(resolve_language_code("fr-CA"), "fr-FR")  # same primary language
        self.assertEqual(resolve_language_code("hi"), "hi-IN")
        self.assertIsNone(resolve_language_code("ta-IN"))
        self.assertIsNone(resolve_language_code("ta"))
        self.assertIsNone(resolve_language_code(None))

    def test_supports_locale_and_tamil_unsupported(self) -> None:
        provider = GeminiLiveRecognitionProvider(KEY, "m")
        self.assertTrue(provider.supports_locale(None))
        self.assertTrue(provider.supports_locale("es-ES"))
        self.assertFalse(provider.supports_locale("ta-IN"))

    def test_parse_accepts_both_casings_and_ignores_noise(self) -> None:
        snake = json.dumps({"server_content": {"interim_input_transcription": {"text": "a"}}})
        self.assertEqual([e.kind for e in parse_server_message(snake)], ["interim"])
        for noise in (
            "not json",
            "[]",
            '{"setupComplete":{}}',
            '{"serverContent":{"x":1}}',
            '{"serverContent":{"inputTranscription":{"text":"  "}}}',
            b"\xff",
        ):
            self.assertEqual(parse_server_message(noise), [], noise)


if __name__ == "__main__":
    unittest.main()
