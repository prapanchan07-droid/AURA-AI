"""WebSocket route tests with a fake streaming provider (no network, no real provider)."""

import asyncio
from concurrent.futures import CancelledError
import json
import os
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from aura_api.main import app
from aura_api.providers.speech.capabilities import elevenlabs_capabilities, sarvam_capabilities
from aura_api.providers.speech.router import AsrRouter, Candidate, RoutingPolicy
from aura_api.providers.speech.streaming import (
    StreamingProviderError,
    StreamingProviderNotice,
    StreamingTranscriptEvent,
)

FRAME = b"\x00\x01" * 1600  # 100 ms of PCM16 16 kHz mono
SENSITIVE = "SENSITIVE-TRANSCRIPT-WORDS"


class FakeSession:
    """Emits scripted events once N audio frames arrived; `end_events` are flushed on stop."""

    def __init__(self, script, end_events=(), fail_after=None) -> None:
        self.script = script  # {frame_count: [events]}
        self.end_events = list(end_events)
        self.fail_after = fail_after
        self.frames = 0
        self.ended = False
        self.closed = False
        self.queue: asyncio.Queue = asyncio.Queue()

    async def send_audio(self, pcm: bytes) -> None:
        self.frames += 1
        for event in self.script.get(self.frames, []):
            self.queue.put_nowait(event)
        if self.fail_after == self.frames:
            self.queue.put_nowait(StreamingProviderError(f"secret detail {SENSITIVE}"))

    async def end_audio(self) -> None:
        self.ended = True
        for event in self.end_events:
            self.queue.put_nowait(event)
        self.queue.put_nowait(None)

    async def events(self):
        while True:
            item = await self.queue.get()
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item

    async def close(self) -> None:
        self.closed = True


class FakeProvider:
    def __init__(self, session=None, supported=True, open_error=None) -> None:
        self.session = session or FakeSession({})
        self.supported = supported
        self.open_error = open_error
        self.opened_locales: list[str | None] = []

    def supports_locale(self, locale):
        return self.supported

    async def open_session(self, locale):
        if self.open_error:
            raise self.open_error
        self.opened_locales.append(locale)
        return self.session


def interim(text):
    return StreamingTranscriptEvent("interim", text)


def final(text):
    return StreamingTranscriptEvent("final", text)


class SpeechSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if not (k.startswith(("AURA_", "SUPABASE_")) or k in ("SARVAM_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"))}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client_cm = TestClient(app)
        self.client = self.client_cm.__enter__()
        self.addCleanup(self.client_cm.__exit__, None, None, None)

    def connect(self, provider, **kwargs):
        app.state.streaming_recognition_provider = provider
        return self.client.websocket_connect("/api/v1/speech/sessions", **kwargs)

    @staticmethod
    def start(ws, locale="en-US", provider=None) -> dict:
        payload = {"type": "start", "locale": locale}
        if provider is not None:
            payload["provider"] = provider
        ws.send_text(json.dumps(payload))
        return ws.receive_json()

    def test_happy_path_unique_utterance_ids_and_clean_stop(self) -> None:
        session = FakeSession(
            {
                1: [interim("what is")],
                2: [final("what is the weather")],
                3: [interim("and tomorrow")],
                4: [final("and tomorrow")],
            }
        )
        provider = FakeProvider(session)
        with self.connect(provider) as ws:
            ready = self.start(ws)
            self.assertEqual(ready["type"], "ready")
            self.assertEqual(ready["max_session_seconds"], 540)
            for _ in range(4):
                ws.send_bytes(FRAME)
            messages = [ws.receive_json() for _ in range(4)]
            ws.send_text(json.dumps({"type": "stop"}))
            self.assertEqual(ws.receive_json(), {"type": "closed", "reason": "client_stop"})
        kinds = [m["type"] for m in messages]
        self.assertEqual(kinds, ["interim", "final", "interim", "final"])
        self.assertEqual(messages[0]["utterance_id"], messages[1]["utterance_id"])
        self.assertEqual(messages[2]["utterance_id"], messages[3]["utterance_id"])
        self.assertNotEqual(messages[1]["utterance_id"], messages[3]["utterance_id"])
        self.assertEqual(messages[1]["text"], "what is the weather")
        self.assertIsNone(messages[1]["detected_locale"])
        self.assertEqual(provider.opened_locales, ["en-US"])
        self.assertTrue(session.ended and session.closed)

    def test_auto_detect_forwards_language_metadata_and_never_translates(self) -> None:
        session = FakeSession(
            {
                1: [StreamingTranscriptEvent("interim", "வண", detected_locale="ta-IN")],
                2: [
                    StreamingTranscriptEvent(
                        "final", "வணக்கம் meeting", detected_locale="ta-IN", language_confidence=0.93
                    )
                ],
                3: [StreamingTranscriptEvent("final", "and Friday", detected_locale="en-IN")],
            }
        )
        provider = FakeProvider(session)
        with self.connect(provider) as ws:
            ws.send_text(json.dumps({"type": "start", "locale": None}))
            self.assertEqual(ws.receive_json()["type"], "ready")
            for _ in range(3):
                ws.send_bytes(FRAME)
            messages = [ws.receive_json() for _ in range(3)]
        self.assertEqual(provider.opened_locales, [None])  # auto-detect requested
        self.assertEqual(messages[0]["detected_locale"], "ta-IN")
        self.assertEqual(messages[1]["text"], "வணக்கம் meeting")
        self.assertEqual(messages[1]["language_confidence"], 0.93)
        self.assertEqual(messages[2]["detected_locale"], "en-IN")
        self.assertIsNone(messages[2]["language_confidence"])

    def test_provider_notices_are_forwarded_and_never_become_transcripts(self) -> None:
        session = FakeSession(
            {
                1: [StreamingProviderNotice("sarvam", "selected"), interim("what is")],
                2: [
                    StreamingProviderNotice("elevenlabs", "fallback", "sarvam"),
                    final("what is the weather"),
                ],
            }
        )
        with self.connect(FakeProvider(session)) as ws:
            self.start(ws)
            ws.send_bytes(FRAME)
            ws.send_bytes(FRAME)
            messages = [ws.receive_json() for _ in range(4)]
        self.assertEqual(
            [m["type"] for m in messages], ["provider", "interim", "provider", "final"]
        )
        self.assertEqual(
            messages[0], {"type": "provider", "provider": "sarvam", "reason": "selected", "previous": None}
        )
        self.assertEqual(
            messages[2],
            {"type": "provider", "provider": "elevenlabs", "reason": "fallback", "previous": "sarvam"},
        )
        # The utterance continues across the switch: same ID, delivered once.
        self.assertEqual(messages[1]["utterance_id"], messages[3]["utterance_id"])
        self.assertEqual(messages[3]["text"], "what is the weather")

    def test_stop_flushes_pending_final_before_closed(self) -> None:
        session = FakeSession({}, end_events=[final("last words")])
        with self.connect(FakeProvider(session)) as ws:
            self.start(ws)
            ws.send_bytes(FRAME)
            ws.send_text(json.dumps({"type": "stop"}))
            self.assertEqual(ws.receive_json()["text"], "last words")
            self.assertEqual(ws.receive_json()["reason"], "client_stop")

    def test_origin_policy(self) -> None:
        provider = FakeProvider()
        previous_origins = app.state.allowed_web_origins
        self.addCleanup(setattr, app.state, "allowed_web_origins", previous_origins)
        app.state.allowed_web_origins = ["https://app.example"]
        # Starlette's WebSocketTestSession.__enter__ cancels its portal task when
        # the server rejects before accept, then calls Future.result() on that
        # cancelled task. Drive the same TestClient ASGI session directly so we
        # can assert the close frame and consume the expected task cancellation.
        rejected = self.connect(provider, headers={"origin": "https://evil.example"})
        with rejected.portal_factory() as portal:
            task, cancel_scope = portal.start_task(rejected._run)
            rejected.portal = portal
            rejected.send({"type": "websocket.connect"})
            message = rejected.receive()
            self.assertEqual((message["type"], message["code"]), ("websocket.close", 1008))
            portal.call(cancel_scope.cancel)
            try:
                task.result(timeout=1)
            except CancelledError:
                pass  # expected after cancelling Starlette's waiting portal task
        for origin in ({"origin": "https://app.example"}, {}):
            with self.connect(provider, headers=origin) as ws:
                self.assertEqual(self.start(ws)["type"], "ready")
                ws.send_text(json.dumps({"type": "stop"}))
                self.assertEqual(
                    ws.receive_json(), {"type": "closed", "reason": "client_stop"}
                )

    def assert_error_then_closed(self, ws, code, retryable, reason="error") -> dict:
        error = ws.receive_json()
        self.assertEqual(
            (error["type"], error["code"], error["retryable"]), ("error", code, retryable)
        )
        self.assertEqual(ws.receive_json(), {"type": "closed", "reason": reason})
        return error

    def test_provider_unavailable_and_unsupported_locale(self) -> None:
        with self.connect(None) as ws:
            ws.send_text(json.dumps({"type": "start"}))
            self.assert_error_then_closed(ws, "provider_unavailable", False)
        provider = FakeProvider(supported=False)
        with self.connect(provider) as ws:
            ws.send_text(json.dumps({"type": "start", "locale": "ta-IN"}))
            self.assert_error_then_closed(ws, "unsupported_locale", False)
        self.assertEqual(provider.opened_locales, [])

    def test_invalid_start_messages(self) -> None:
        for first in (
            "not json",
            json.dumps({"type": "stop"}),
            json.dumps({"type": "start", "locale": 5}),
            json.dumps({"type": "start", "locale": "x"}),
            json.dumps([1]),
        ):
            with self.subTest(first=first), self.connect(FakeProvider()) as ws:
                ws.send_text(first)
                self.assert_error_then_closed(ws, "invalid_message", False)
        with self.connect(FakeProvider()) as ws:  # binary before start
            ws.send_bytes(FRAME)
            self.assert_error_then_closed(ws, "invalid_message", False)

    def test_bad_frames_and_limits(self) -> None:
        cases = {
            "odd": (b"\x00" * 3, "invalid_message"),
            "empty": (b"", "invalid_message"),
            "frame_too_big": (b"\x00" * 65_538, "audio_too_large"),
        }
        for name, (frame, code) in cases.items():
            with self.subTest(name), self.connect(FakeProvider()) as ws:
                self.start(ws)
                ws.send_bytes(frame)
                self.assert_error_then_closed(ws, code, False)
        app.state.speech_stream_max_seconds = 1  # total cap = 16 s of audio = 512 000 bytes
        with self.connect(FakeProvider()) as ws:
            self.start(ws)
            for _ in range(8):
                ws.send_bytes(b"\x00" * 65_536)
            self.assert_error_then_closed(ws, "audio_too_large", False)

    def test_unknown_text_message_after_start(self) -> None:
        with self.connect(FakeProvider()) as ws:
            self.start(ws)
            ws.send_text(json.dumps({"type": "hello"}))
            self.assert_error_then_closed(ws, "invalid_message", False)

    def test_session_expiry_is_retryable(self) -> None:
        provider = FakeProvider()
        with self.connect(provider) as ws:
            app.state.speech_stream_max_seconds = 0.3
            ready = self.start(ws)
            self.assertEqual(ready["max_session_seconds"], 0.3)
            self.assert_error_then_closed(ws, "session_expired", True, reason="session_expired")
        self.assertTrue(provider.session.closed)

    def test_expiry_flushes_pending_final_before_error_and_closed(self) -> None:
        session = FakeSession({}, end_events=[final("pending words")])
        provider = FakeProvider(session)
        with self.connect(provider) as ws:
            app.state.speech_stream_max_seconds = 0.5
            ready = self.start(ws)
            self.assertEqual(ready["type"], "ready")
            ws.send_bytes(FRAME)
            self.assertEqual(ws.receive_json()["text"], "pending words")
            self.assert_error_then_closed(
                ws, "session_expired", True, reason="session_expired"
            )
        self.assertTrue(session.ended and session.closed)

    def test_start_provider_prefers_requested_eligible_router_candidate(self) -> None:
        sarvam = FakeProvider()
        elevenlabs = FakeProvider()
        router = AsrRouter(
            [
                Candidate("sarvam", sarvam, sarvam_capabilities()),
                Candidate("elevenlabs", elevenlabs, elevenlabs_capabilities()),
            ],
            RoutingPolicy(),
        )
        with self.connect(router) as ws:
            self.assertEqual(self.start(ws, provider="ELEVENLABS")["type"], "ready")
            notice = ws.receive_json()
            self.assertEqual(notice["type"], "provider")
            self.assertEqual(notice["provider"], "elevenlabs")
            ws.send_text(json.dumps({"type": "stop"}))
            self.assertEqual(ws.receive_json(), {"type": "closed", "reason": "client_stop"})
        self.assertEqual(sarvam.opened_locales, [])
        self.assertEqual(elevenlabs.opened_locales, ["en-US"])

    def test_start_provider_is_ignored_when_not_eligible(self) -> None:
        sarvam = FakeProvider(supported=False)
        elevenlabs = FakeProvider()
        router = AsrRouter(
            [
                Candidate("sarvam", sarvam, sarvam_capabilities()),
                Candidate("elevenlabs", elevenlabs, elevenlabs_capabilities()),
            ],
            RoutingPolicy(),
        )
        with self.connect(router) as ws:
            self.assertEqual(self.start(ws, provider="sarvam")["type"], "ready")
            notice = ws.receive_json()
            self.assertEqual((notice["type"], notice["provider"]), ("provider", "elevenlabs"))
            ws.send_text(json.dumps({"type": "stop"}))
            self.assertEqual(ws.receive_json(), {"type": "closed", "reason": "client_stop"})
        self.assertEqual(sarvam.opened_locales, [])
        self.assertEqual(elevenlabs.opened_locales, ["en-US"])

    def test_provider_failure_mid_stream_is_generic(self) -> None:
        markers = (
            "sk-live-test-key",
            "postgresql://user:pass@db.example/aura",
            FRAME.hex(),
            SENSITIVE,
        )
        failure = FakeSession({}, fail_after=1)
        failure.send_audio = mock.AsyncMock(
            side_effect=StreamingProviderError(" ".join(markers))
        )
        with self.assertLogs("aura_api.speech_session", level="INFO") as logs:
            with self.connect(FakeProvider(failure)) as ws:
                self.start(ws)
                ws.send_bytes(FRAME)
                error = self.assert_error_then_closed(ws, "provider_failed", True)
        captured = json.dumps(error) + "\n".join(logs.output)
        for marker in markers:
            self.assertNotIn(marker, captured)
        self.assertTrue(failure.closed)

    def test_open_failure_is_generic(self) -> None:
        provider = FakeProvider(open_error=StreamingProviderError(f"url with key {SENSITIVE}"))
        with self.connect(provider) as ws:
            ws.send_text(json.dumps({"type": "start", "locale": "en-US"}))
            error = self.assert_error_then_closed(ws, "provider_failed", True)
        self.assertNotIn(SENSITIVE, json.dumps(error))

    def test_client_disconnect_closes_provider_session(self) -> None:
        session = FakeSession({})
        with self.connect(FakeProvider(session)) as ws:
            self.start(ws)
            ws.send_bytes(FRAME)
            ws.close()
            for _ in range(200):  # up to 10 s: generous on a loaded machine
                if session.closed:
                    break
                import time

                time.sleep(0.05)
        self.assertTrue(session.closed)

    def test_transcripts_and_audio_are_never_logged(self) -> None:
        session = FakeSession({1: [final(SENSITIVE)]})
        with self.assertLogs("aura_api.speech_session", level="INFO") as logs:
            with self.connect(FakeProvider(session)) as ws:
                self.start(ws)
                ws.send_bytes(FRAME)
                self.assertEqual(ws.receive_json()["text"], SENSITIVE)
                ws.send_text(json.dumps({"type": "stop"}))
                ws.receive_json()
        joined = "\n".join(logs.output)
        self.assertNotIn(SENSITIVE, joined)
        self.assertIn("started", joined)

    def test_batch_transcription_endpoint_still_present(self) -> None:
        r = self.client.post(
            "/api/v1/speech/transcriptions",
            files={"audio": ("a.webm", b"abc", "audio/webm")},
        )
        self.assertEqual(r.status_code, 503)  # unconfigured, not 404


class StreamingConfigTests(unittest.TestCase):
    def test_provider_built_only_with_key_and_model(self) -> None:
        from aura_api.main import create_streaming_recognition_provider, read_stream_max_seconds

        base = {k: v for k, v in os.environ.items() if not (k.startswith(("AURA_", "SUPABASE_")) or k in ("SARVAM_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"))}
        with mock.patch.dict(os.environ, base, clear=True):
            self.assertIsNone(create_streaming_recognition_provider())
            os.environ["AURA_SPEECH_GEMINI_API_KEY"] = "k"
            self.assertIsNone(create_streaming_recognition_provider())
            os.environ["AURA_SPEECH_GEMINI_MODEL"] = "m"
            self.assertIsNotNone(create_streaming_recognition_provider())
            self.assertEqual(read_stream_max_seconds(), 540)
            for raw, expected in (("5", 30), ("9999", 590), ("abc", 540), ("120", 120)):
                os.environ["AURA_SPEECH_STREAM_MAX_SECONDS"] = raw
                self.assertEqual(read_stream_max_seconds(), expected)


class ContractSyncTests(unittest.TestCase):
    """contracts/voice-session.md must list exactly what the backend implements."""

    @staticmethod
    def _contract() -> str:
        from pathlib import Path

        path = Path(__file__).resolve().parents[3] / "contracts" / "voice-session.md"
        return path.read_text(encoding="utf-8")

    @classmethod
    def _names(cls, heading: str) -> set[str]:
        import re

        text = cls._contract()
        start = text.index(heading) + len(heading)
        rest = text[start:]
        match = re.search(r"\n#{2,3} ", rest)
        body = rest[: match.start()] if match else rest
        return set(re.findall(r"^\| `([a-z_]+)`", body, re.MULTILINE))

    def test_error_codes_match_the_route(self) -> None:
        from aura_api.speech_session import _GENERIC_MESSAGES, _RETRYABLE

        self.assertEqual(self._names("### Error codes"), set(_GENERIC_MESSAGES))
        self.assertLessEqual(_RETRYABLE, set(_GENERIC_MESSAGES))

    def test_server_message_types_match_the_route(self) -> None:
        import inspect
        import re

        from aura_api import speech_session

        used = set(re.findall(r'"type": "([a-z]+)"', inspect.getsource(speech_session)))
        self.assertEqual(self._names("## Server -> client messages"), used)

    def test_limits_match_the_documented_values(self) -> None:
        from aura_api import speech_session

        text = self._contract()
        self.assertIn(f"{speech_session.MAX_FRAME_BYTES:,}".replace(",", " "), text)
        self.assertIn(str(speech_session.BUFFERED_AUDIO_ALLOWANCE_SECONDS), text)


class VoiceToChatTests(unittest.TestCase):
    """Mocked end to end: a streamed final transcript is submitted to the existing chat API."""

    def test_final_transcript_gets_a_chat_reply_and_is_stored(self) -> None:
        env = {k: v for k, v in os.environ.items() if not (k.startswith(("AURA_", "SUPABASE_")) or k in ("SARVAM_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"))}
        with mock.patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            session = FakeSession({1: [interim("what time"), final("What time is it?")]})
            app.state.streaming_recognition_provider = FakeProvider(session)
            with client.websocket_connect("/api/v1/speech/sessions") as ws:
                ws.send_text(json.dumps({"type": "start", "locale": "en-US"}))
                self.assertEqual(ws.receive_json()["type"], "ready")
                ws.send_bytes(FRAME)
                ws.receive_json()  # interim
                spoken = ws.receive_json()
                ws.send_text(json.dumps({"type": "stop"}))
                ws.receive_json()
            self.assertEqual(spoken["type"], "final")
            reply = client.post("/api/v1/chat/messages", json={"message": spoken["text"]})
            self.assertEqual(reply.status_code, 200)
            self.assertIn("What time is it?", reply.json()["content"])
            history = client.get(
                f"/api/v1/chat/conversations/{reply.json()['conversation_id']}/messages"
            ).json()["messages"]
            self.assertEqual(history[0]["content"], "What time is it?")


if __name__ == "__main__":
    unittest.main()
