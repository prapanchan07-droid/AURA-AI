"""ElevenLabs Scribe realtime adapter tests against a local fake WebSocket server (no network)."""

import asyncio
import base64
import json
import unittest
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from aura_api.providers.speech.elevenlabs_stt import (
    ElevenLabsStreamingRecognitionProvider,
    resolve_language,
)
from aura_api.providers.speech.streaming import StreamingProviderError

KEY = "el-test-secret-key"


class FakeElevenLabs:
    def __init__(self, script: Callable[[ServerConnection, "FakeElevenLabs"], Awaitable[None]]):
        self.script = script
        self.received: list[dict] = []
        self.path = ""
        self.headers: dict[str, str] = {}

    async def handler(self, connection: ServerConnection) -> None:
        request = connection.request
        self.path = request.path if request else ""
        self.headers = {k.lower(): v for k, v in (request.headers.raw_items() if request else [])}
        await self.script(connection, self)

    async def read_until_commit(self, connection: ServerConnection) -> None:
        async for raw in connection:
            message = json.loads(raw)
            self.received.append(message)
            if message.get("commit"):
                return

    @property
    def query(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}


async def _idle(connection: ServerConnection, fake: FakeElevenLabs) -> None:
    await asyncio.sleep(0.3)


def _final(text: str, language: str | None = None) -> str:
    return json.dumps(
        {"message_type": "committed_transcript_with_timestamps", "text": text,
         "language_code": language, "words": []}
    )


def _plain(text: str) -> str:
    return json.dumps({"message_type": "committed_transcript", "text": text})


class ElevenLabsSttTests(unittest.IsolatedAsyncioTestCase):
    async def _provider(self, fake: FakeElevenLabs, **kwargs: object):
        server = await serve(fake.handler, "127.0.0.1", 0)
        self.addAsyncCleanup(self._close, server)
        port = next(iter(server.sockets)).getsockname()[1]
        options: dict[str, object] = {"end_grace_seconds": 0.5, "pair_wait_seconds": 0.1}
        options.update(kwargs)
        return ElevenLabsStreamingRecognitionProvider(
            api_key=KEY, base_url=f"ws://127.0.0.1:{port}", **options
        )

    @staticmethod
    async def _close(server) -> None:
        server.close()
        await server.wait_closed()

    async def test_connection_parameters_and_header_auth(self) -> None:
        fake = FakeElevenLabs(_idle)
        session = await (await self._provider(fake)).open_session(None)
        await session.close()
        self.assertTrue(fake.path.startswith("/v1/speech-to-text/realtime?"))
        self.assertEqual(
            fake.query,
            {
                "model_id": "scribe_v2_realtime",
                "audio_format": "pcm_16000",
                "commit_strategy": "vad",
                "include_timestamps": "true",
                "include_language_detection": "true",
            },
        )
        self.assertEqual(fake.headers.get("xi-api-key"), KEY)
        self.assertNotIn(KEY, fake.path)  # never in the URL, and no token query parameter
        self.assertNotIn("token", fake.query)

    async def test_explicit_language_and_alternative_model_are_sent(self) -> None:
        fake = FakeElevenLabs(_idle)
        provider = await self._provider(fake, model="scribe_v3_live")
        session = await provider.open_session("ta-IN")
        await session.close()
        self.assertEqual(fake.query["language_code"], "ta")
        self.assertEqual(fake.query["model_id"], "scribe_v3_live")

    async def test_audio_chunk_format_and_commit_on_end(self) -> None:
        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await fake.read_until_commit(connection)

        fake = FakeElevenLabs(script)
        session = await (await self._provider(fake)).open_session(None)
        await session.send_audio(b"\x01\x02\x03\x04")
        await session.end_audio()
        await asyncio.sleep(0.2)
        await session.close()
        self.assertEqual(
            fake.received[0],
            {
                "message_type": "input_audio_chunk",
                "audio_base_64": base64.b64encode(b"\x01\x02\x03\x04").decode(),
                "commit": False,
                "sample_rate": 16000,
            },
        )
        last = fake.received[-1]
        self.assertTrue(last["commit"])
        self.assertEqual(last["sample_rate"], 16000)

    async def test_interim_then_paired_final_with_normalized_language(self) -> None:
        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await connection.send(json.dumps({"message_type": "session_started", "session_id": "s"}))
            await connection.send(json.dumps({"message_type": "partial_transcript", "text": "வண"}))
            await connection.send(_plain("வணக்கம் meeting"))
            await connection.send(_final("வணக்கம் meeting", "tam"))
            await asyncio.sleep(0.5)

        fake = FakeElevenLabs(script)
        session = await (await self._provider(fake)).open_session(None)
        events = []
        async for event in session.events():
            events.append(event)
            if event.kind == "final":
                break
        await session.close()
        self.assertEqual(
            [(e.kind, e.text, e.detected_locale) for e in events],
            [("interim", "வண", None), ("final", "வணக்கம் meeting", "ta")],
        )

    async def test_timestamped_first_then_plain_is_a_single_final(self) -> None:
        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await connection.send(_final("good morning", "eng"))
            await connection.send(_plain("good morning"))  # twin must not become a second final
            await connection.send(_final("second one", "eng"))
            await fake.read_until_commit(connection)

        fake = FakeElevenLabs(script)
        session = await (await self._provider(fake)).open_session(None)
        await session.end_audio()
        events = [e async for e in session.events()]
        await session.close()
        self.assertEqual([(e.text, e.detected_locale) for e in events],
                         [("good morning", "en"), ("second one", "en")])

    async def test_plain_only_final_is_emitted_after_the_pair_wait(self) -> None:
        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await connection.send(_plain("only plain"))
            await asyncio.sleep(1)

        fake = FakeElevenLabs(script)
        session = await (await self._provider(fake)).open_session(None)
        event = await asyncio.wait_for(anext(session.events()), 2)
        await session.close()
        self.assertEqual((event.kind, event.text, event.detected_locale), ("final", "only plain", None))

    async def test_late_timestamped_twin_does_not_emit_a_second_final(self) -> None:
        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await connection.send(_plain("delayed twin"))
            await asyncio.sleep(0.55)  # later than the 0.4 second pairing window
            await connection.send(_final("delayed twin", "eng"))
            await fake.read_until_commit(connection)

        fake = FakeElevenLabs(script)
        provider = await self._provider(
            fake, pair_wait_seconds=0.4, end_grace_seconds=1.0
        )
        session = await provider.open_session(None)
        await session.end_audio()
        events = [event async for event in session.events()]
        await session.close()
        self.assertEqual(
            [(event.kind, event.text) for event in events], [("final", "delayed twin")]
        )

    async def test_language_switch_and_original_text_preserved(self) -> None:
        texts = [
            ("நாளைக்கு meeting இருக்கு", "tam"),
            ("naalaikku meeting irukku", "tam"),  # romanized Tamil stays as written
            ("రేపు office కి వెళ్తున్నాను", "tel"),
            ("ನಾಳೆ meeting ಇದೆ", "kan"),
            ("നാളെ meeting ഉണ്ട്", "mal"),
            ("and what about Friday", "eng"),
        ]

        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            for text, language in texts:
                await connection.send(_final(text, language))
            await fake.read_until_commit(connection)

        fake = FakeElevenLabs(script)
        session = await (await self._provider(fake)).open_session(None)
        await session.end_audio()
        events = [e async for e in session.events()]
        await session.close()
        self.assertEqual([e.text for e in events], [t for t, _ in texts])
        self.assertEqual([e.detected_locale for e in events], ["ta", "ta", "te", "kn", "ml", "en"])

    async def test_null_or_odd_language_metadata_is_tolerated(self) -> None:
        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await connection.send(_final("one", None))
            await connection.send(_final("two", "not a tag!!"))
            await connection.send("not json")
            await connection.send(json.dumps({"message_type": "warning", "text": "x"}))
            await fake.read_until_commit(connection)

        fake = FakeElevenLabs(script)
        session = await (await self._provider(fake)).open_session(None)
        await session.end_audio()
        events = [e async for e in session.events()]
        await session.close()
        self.assertEqual([(e.text, e.detected_locale) for e in events],
                         [("one", None), ("two", None)])

    async def test_fatal_error_is_sanitized_and_nonfatal_is_skipped(self) -> None:
        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await connection.send(json.dumps({"message_type": "commit_throttled", "error": f"x {KEY}"}))
            await connection.send(_final("still works", None))
            await connection.send(json.dumps({"message_type": "quota_exceeded", "error": f"bad {KEY}"}))
            await asyncio.sleep(0.5)

        fake = FakeElevenLabs(script)
        session = await (await self._provider(fake)).open_session(None)
        seen: list[str] = []
        with self.assertLogs("aura_api.speech.elevenlabs", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                async for event in session.events():
                    seen.append(event.text)
        await session.close()
        self.assertEqual(seen, ["still works"])
        joined = "\n".join(logs.output)
        self.assertIn("type=commit_throttled fatal=False", joined)
        self.assertIn("type=quota_exceeded fatal=True model=scribe_v2_realtime", joined)
        self.assertNotIn(KEY, joined + str(ctx.exception))
        self.assertNotIn("bad", joined)  # provider message text is never logged

    async def test_unexpected_disconnect_raises_but_stop_then_close_is_clean(self) -> None:
        async def drop(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await asyncio.sleep(0.05)
            await connection.close(code=1011, reason=f"oops {KEY}")

        fake = FakeElevenLabs(drop)
        session = await (await self._provider(fake)).open_session(None)
        with self.assertLogs("aura_api.speech.elevenlabs", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                async for _ in session.events():
                    pass
        await session.close()
        self.assertIn("code=1011", "\n".join(logs.output))
        self.assertNotIn(KEY, "\n".join(logs.output) + str(ctx.exception))

        async def finish(connection: ServerConnection, fake2: FakeElevenLabs) -> None:
            await fake2.read_until_commit(connection)
            await connection.close()

        fake2 = FakeElevenLabs(finish)
        session = await (await self._provider(fake2)).open_session(None)
        await session.end_audio()
        self.assertEqual([e async for e in session.events()], [])
        await session.close()
        await session.close()  # idempotent

    async def test_silent_server_after_stop_ends_after_grace(self) -> None:
        async def script(connection: ServerConnection, fake: FakeElevenLabs) -> None:
            await fake.read_until_commit(connection)
            await asyncio.sleep(5)

        fake = FakeElevenLabs(script)
        session = await (await self._provider(fake)).open_session(None)
        await session.end_audio()
        self.assertEqual([e async for e in session.events()], [])
        await session.close()

    async def test_connect_rejection_logs_status_only(self) -> None:
        async def reject(connection, request: Request) -> Response:
            return connection.respond(401, f"nope {KEY}\n")

        server = await serve(lambda c: asyncio.sleep(0), "127.0.0.1", 0, process_request=reject)
        self.addAsyncCleanup(self._close, server)
        port = next(iter(server.sockets)).getsockname()[1]
        provider = ElevenLabsStreamingRecognitionProvider(KEY, base_url=f"ws://127.0.0.1:{port}")
        with self.assertLogs("aura_api.speech.elevenlabs", level="WARNING") as logs:
            with self.assertRaises(StreamingProviderError) as ctx:
                await provider.open_session(None)
        self.assertIn("code=401", "\n".join(logs.output))
        self.assertNotIn(KEY, "\n".join(logs.output) + str(ctx.exception))

    async def test_connect_timeout(self) -> None:
        async def silent(reader, writer) -> None:  # accepts TCP but never completes the handshake
            await asyncio.sleep(1)
            writer.close()  # otherwise wait_closed() would wait for this connection forever

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        self.addAsyncCleanup(self._close, server)
        port = server.sockets[0].getsockname()[1]
        provider = ElevenLabsStreamingRecognitionProvider(
            KEY, base_url=f"ws://127.0.0.1:{port}", connect_timeout_seconds=0.2
        )
        with self.assertLogs("aura_api.speech.elevenlabs", level="WARNING"):
            with self.assertRaises(StreamingProviderError):
                await provider.open_session(None)

    async def test_debug_transport_logging_redacts_the_key_header(self) -> None:
        fake = FakeElevenLabs(_idle)
        with self.assertLogs("aura_api.speech.elevenlabs.transport", level="DEBUG") as logs:
            session = await (await self._provider(fake)).open_session(None)
            await session.close()
        joined = "\n".join(logs.output)
        self.assertIn("REDACTED", joined)
        self.assertNotIn(KEY, joined)


class PureTests(unittest.TestCase):
    def test_language_resolution(self) -> None:
        for locale in (None, "", "auto"):
            self.assertEqual(resolve_language(locale), (True, None))
        for locale, code in (("ta-IN", "ta"), ("TE", "te"), ("kn_IN", "kn"), ("ml", "ml"), ("en-US", "en")):
            self.assertEqual(resolve_language(locale), (True, code))
        for locale in ("tcy", "fr-FR", "hi-IN"):
            self.assertEqual(resolve_language(locale)[0], False, locale)

    def test_supports_locale_and_bad_settings_are_rejected(self) -> None:
        provider = ElevenLabsStreamingRecognitionProvider(KEY)
        self.assertTrue(provider.supports_locale(None))
        self.assertFalse(provider.supports_locale("tcy"))
        with self.assertRaises(ValueError):
            ElevenLabsStreamingRecognitionProvider(KEY, model="scribe_v9")
        with self.assertRaises(ValueError):
            ElevenLabsStreamingRecognitionProvider(KEY, commit_strategy="sometimes")

    def test_unsupported_locale_does_not_connect(self) -> None:
        provider = ElevenLabsStreamingRecognitionProvider(KEY, base_url="ws://127.0.0.1:1")
        with self.assertRaises(StreamingProviderError):
            asyncio.run(provider.open_session("tcy"))


if __name__ == "__main__":
    unittest.main()
