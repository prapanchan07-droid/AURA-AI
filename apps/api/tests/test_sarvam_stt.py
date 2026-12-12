"""Sarvam streaming ASR adapter tests against a local fake WebSocket server (no network)."""

import asyncio
import base64
import json
import unittest
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from aura_api.providers.speech.sarvam_stt import (
    SarvamStreamingRecognitionProvider,
    resolve_language_code,
)
from aura_api.providers.speech.streaming import StreamingProviderError

KEY = "sv-test-secret-key"


class FakeSarvam:
    def __init__(self, script: Callable[[ServerConnection, "FakeSarvam"], Awaitable[None]]):
        self.script = script
        self.received: list[dict] = []
        self.path = ""
        self.headers: dict[str, str] = {}

    async def handler(self, connection: ServerConnection) -> None:
        request = connection.request
        self.path = request.path if request else ""
        self.headers = {k.lower(): v for k, v in (request.headers.raw_items() if request else [])}
        await self.script(connection, self)

    async def read_until_end(self, connection: ServerConnection) -> None:
        async for raw in connection:
            message = json.loads(raw)
            self.received.append(message)
            if message.get("event") == "end":
                return

    @property
    def query(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}


async def _noop(connection: ServerConnection, fake: FakeSarvam) -> None:
    await asyncio.sleep(0.3)


class SarvamSttTests(unittest.IsolatedAsyncioTestCase):
    async def _provider(self, fake: FakeSarvam, **kwargs: object):
        server = await serve(fake.handler, "127.0.0.1", 0)
        self.addAsyncCleanup(self._close, server)
        port = next(iter(server.sockets)).getsockname()[1]
        return SarvamStreamingRecognitionProvider(
            api_key=KEY, base_url=f"ws://127.0.0.1:{port}", end_grace_seconds=0.5, **kwargs
        )

    @staticmethod
    async def _close(server) -> None:
        server.close()
        await server.wait_closed()

    async def test_connection_parameters_and_header_auth(self) -> None:
        fake = FakeSarvam(_noop)
        session = await (await self._provider(fake)).open_session(None)
        await session.close()
        self.assertTrue(fake.path.startswith("/speech-to-text-realtime/ws?"))
        self.assertEqual(
            fake.query,
            {
                "language_code": "auto",
                "model": "saaras:v4",
                "mode": "codemix",
                "stream_type": "balanced",
                "endpointing": "vad",
                "encoding": "linear16",
                "sample_rate": "16000",
            },
        )
        self.assertEqual(fake.headers.get("api-subscription-key"), KEY)
        self.assertNotIn(KEY, fake.path)  # the key never appears in the URL

    async def test_audio_input_message_format(self) -> None:
        async def script(connection: ServerConnection, fake: FakeSarvam) -> None:
            await fake.read_until_end(connection)

        fake = FakeSarvam(script)
        session = await (await self._provider(fake)).open_session("en-IN")
        await session.send_audio(b"\x01\x02\x03\x04")
        await session.end_audio()
        await asyncio.sleep(0.2)
        await session.close()
        self.assertEqual(
            fake.received[0],
            {"event": "audio_input", "audio": base64.b64encode(b"\x01\x02\x03\x04").decode()},
        )
        self.assertEqual(fake.received[-1], {"event": "end"})

    async def test_partial_and_final_events_with_language_metadata(self) -> None:
        async def script(connection: ServerConnection, fake: FakeSarvam) -> None:
            await connection.send(json.dumps({"event": "session.begin", "request_id": "r"}))
            await connection.send(json.dumps({"event": "vad.speech_start", "utterance_idx": 0}))
            await connection.send(
                json.dumps(
                    {"event": "transcript.partial", "utterance_idx": 0, "text": "hel", "language": "en-IN"}
                )
            )
            await connection.send(
                json.dumps(
                    {
                        "event": "transcript.final",
                        "utterance_idx": 0,
                        "text": " hello there ",
                        "language": "en-IN",
                        "language_confidence": 0.97,
                    }
                )
            )
            await connection.send(json.dumps({"event": "session.end", "request_id": "r"}))

        fake = FakeSarvam(script)
        session = await (await self._provider(fake)).open_session(None)
        events = [e async for e in session.events()]
        await session.close()
        self.assertEqual(
            [(e.kind, e.text, e.detected_locale, e.language_confidence) for e in events],
            [("interim", "hel", "en-IN", None), ("final", "hello there", "en-IN", 0.97)],
        )

    async def test_language_switch_within_one_session(self) -> None:
        async def script(connection: ServerConnection, fake: FakeSarvam) -> None:
            for idx, (lang, text) in enumerate(
                [("en-IN", "good morning"), ("ta-IN", "வணக்கம் எப்படி இருக்கீங்க")]
            ):
                await connection.send(
                    json.dumps(
                        {
                            "event": "transcript.final",
                            "utterance_idx": idx,
                            "text": text,
                            "language": lang,
                            "language_confidence": 0.9,
                        }
                    )
                )
            await connection.send(json.dumps({"event": "session.end"}))

        fake = FakeSarvam(script)
        session = await (await self._provider(fake)).open_session(None)
        events = [e async for e in session.events()]
        await session.close()
        self.assertEqual([e.detected_locale for e in events], ["en-IN", "ta-IN"])
        self.assertEqual(events[1].text, "வணக்கம் எப்படி இருக்கீங்க")

    async def test_each_language_sends_its_code_and_preserves_native_text(self) -> None:
        samples = {
            "ta-IN": "இன்று வானிலை எப்படி இருக்கும்",
            "te-IN": "ఈ రోజు వాతావరణం ఎలా ఉంది",
            "kn-IN": "ಇಂದು ಹವಾಮಾನ ಹೇಗಿದೆ",
            "ml-IN": "ഇന്ന് കാലാവസ്ഥ എങ്ങനെയുണ്ട്",
            "en-IN": "what is the weather today",
        }
        for code, text in samples.items():
            with self.subTest(code):

                async def script(connection, fake, code=code, text=text) -> None:
                    await connection.send(
                        json.dumps(
                            {"event": "transcript.final", "text": text, "language": code,
                             "language_confidence": 0.95}
                        )
                    )
                    await connection.send(json.dumps({"event": "session.end"}))

                fake = FakeSarvam(script)
                session = await (await self._provider(fake)).open_session(code)
                events = [e async for e in session.events()]
                await session.close()
                self.assertEqual(fake.query["language_code"], code)
                self.assertEqual([(e.text, e.detected_locale) for e in events], [(text, code)])

    async def test_code_mixed_and_romanized_text_is_never_altered(self) -> None:
        texts = [
            "நாளைக்கு meeting இருக்கு",  # Tamil + English
            "naalaikku meeting irukku",  # romanized Tamil (Tanglish)
            "రేపు office కి వెళ్తున్నాను",  # Telugu + English
            "ನಾಳೆ meeting ಇದೆ",  # Kannada + English
            "നാളെ meeting ഉണ്ട്",  # Malayalam + English
        ]

        async def script(connection: ServerConnection, fake: FakeSarvam) -> None:
            for text in texts:
                await connection.send(json.dumps({"event": "transcript.final", "text": text}))
            await connection.send(json.dumps({"event": "session.end"}))

        fake = FakeSarvam(script)
        session = await (await self._provider(fake)).open_session(None)
        events = [e async for e in session.events()]
        await session.close()
        self.assertEqual([e.text for e in events], texts)  # verbatim, no translation

    async def test_end_then_session_end_or_grace_timeout_finishes(self) -> None:
        async def script(connection: ServerConnection, fake: FakeSarvam) -> None:
            await fake.read_until_end(connection)
            await asyncio.sleep(5)  # silent server: the grace timeout must end events()

        fake = FakeSarvam(script)
        session = await (await self._provider(fake)).open_session(None)
        await session.end_audio()
        self.assertEqual([e async for e in session.events()], [])
        await session.close()

    async def test_fatal_error_is_sanitized_and_nonfatal_is_skipped(self) -> None:
        async def script(connection: ServerConnection, fake: FakeSarvam) -> None:
            await connection.send(
                json.dumps({"event": "error", "code": "chunk_too_large", "is_fatal": False,
                            "message": f"detail {KEY}"})
            )
            await connection.send(json.dumps({"event": "transcript.final", "text": "still works"}))
            await connection.send(
                json.dumps({"event": "error", "code": "invalid_subscription_key", "is_fatal": True,
                            "message": f"bad key {KEY}", "status_code": 401})
            )

        fake = FakeSarvam(script)
        session = await (await self._provider(fake)).open_session(None)
        seen: list[str] = []
        with self.assertLogs("aura_api.speech.sarvam", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                async for event in session.events():
                    seen.append(event.text)
        await session.close()
        self.assertEqual(seen, ["still works"])
        joined = "\n".join(logs.output)
        self.assertIn("code=chunk_too_large fatal=False", joined)
        self.assertIn("code=invalid_subscription_key fatal=True", joined)
        self.assertNotIn(KEY, joined + str(ctx.exception))
        self.assertNotIn("detail", joined)  # provider message text is never logged

    async def test_close_code_1003_is_sanitized(self) -> None:
        async def script(connection: ServerConnection, fake: FakeSarvam) -> None:
            await asyncio.sleep(0.05)
            await connection.close(code=1003, reason=f"quota {KEY}")

        fake = FakeSarvam(script)
        session = await (await self._provider(fake)).open_session(None)
        with self.assertLogs("aura_api.speech.sarvam", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                async for _ in session.events():
                    pass
        await session.close()
        self.assertIn("code=1003", "\n".join(logs.output))
        self.assertNotIn(KEY, "\n".join(logs.output) + str(ctx.exception))

    async def test_connect_rejection_logs_status_only(self) -> None:
        async def reject(connection, request: Request) -> Response:
            return connection.respond(401, f"nope {KEY}\n")

        server = await serve(lambda c: asyncio.sleep(0), "127.0.0.1", 0, process_request=reject)
        self.addAsyncCleanup(self._close, server)
        port = next(iter(server.sockets)).getsockname()[1]
        provider = SarvamStreamingRecognitionProvider(KEY, base_url=f"ws://127.0.0.1:{port}")
        with self.assertLogs("aura_api.speech.sarvam", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                await provider.open_session(None)
        self.assertIn("code=401", "\n".join(logs.output))
        self.assertNotIn(KEY, "\n".join(logs.output) + str(ctx.exception))

    async def test_debug_transport_logging_redacts_the_key_header(self) -> None:
        fake = FakeSarvam(_noop)
        with self.assertLogs("aura_api.speech.sarvam.transport", level="DEBUG") as logs:
            session = await (await self._provider(fake)).open_session(None)
            await session.close()
        joined = "\n".join(logs.output)
        self.assertIn("REDACTED", joined)
        self.assertNotIn(KEY, joined)

    async def test_unsupported_locale_does_not_connect(self) -> None:
        provider = SarvamStreamingRecognitionProvider(KEY, base_url="ws://127.0.0.1:1")
        with self.assertRaises(StreamingProviderError):
            await provider.open_session("tcy")  # Tulu: not in Sarvam's published list

    async def test_malformed_and_odd_messages_are_tolerated(self) -> None:
        async def script(connection: ServerConnection, fake: FakeSarvam) -> None:
            await connection.send("not json")
            await connection.send("[1, 2]")
            await connection.send(json.dumps({"event": "mystery"}))
            await connection.send(json.dumps({"event": "transcript.final", "text": "   "}))
            await connection.send(  # `type` key and nested `data`, odd metadata
                json.dumps({"type": "transcript.final",
                            "data": {"text": "nested ok", "language": "not a tag!!",
                                     "language_confidence": 7}})
            )
            await connection.send(json.dumps({"event": "session.end"}))

        fake = FakeSarvam(script)
        session = await (await self._provider(fake)).open_session(None)
        events = [e async for e in session.events()]
        await session.close()
        self.assertEqual([(e.text, e.detected_locale, e.language_confidence) for e in events],
                         [("nested ok", None, None)])


class PureTests(unittest.TestCase):
    def test_locale_mapping(self) -> None:
        for locale in (None, "", "auto", "unknown", "  "):
            self.assertEqual(resolve_language_code(locale), "auto", locale)
        self.assertEqual(resolve_language_code("ta-IN"), "ta-IN")
        self.assertEqual(resolve_language_code("TA_in"), "ta-IN")
        self.assertEqual(resolve_language_code("ta"), "ta-IN")
        self.assertEqual(resolve_language_code("te"), "te-IN")
        self.assertEqual(resolve_language_code("kn-IN"), "kn-IN")
        self.assertEqual(resolve_language_code("ml"), "ml-IN")
        self.assertEqual(resolve_language_code("en-US"), "en-IN")
        self.assertEqual(resolve_language_code("od-IN"), "or-IN")
        self.assertEqual(resolve_language_code("kok-IN"), "kok-IN")
        for unsupported in ("tcy", "tcy-IN", "zh-CN", "fr-FR"):
            self.assertIsNone(resolve_language_code(unsupported), unsupported)

    def test_supports_locale_and_translate_mode_is_refused(self) -> None:
        provider = SarvamStreamingRecognitionProvider(KEY)
        self.assertTrue(provider.supports_locale(None))
        self.assertTrue(provider.supports_locale("ml-IN"))
        self.assertFalse(provider.supports_locale("tcy"))
        with self.assertRaises(ValueError):
            SarvamStreamingRecognitionProvider(KEY, mode="translate")  # must not translate
        with self.assertRaises(ValueError):
            SarvamStreamingRecognitionProvider(KEY, mode="bogus")


if __name__ == "__main__":
    unittest.main()
