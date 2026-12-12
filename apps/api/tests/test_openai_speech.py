import os
import unittest
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from aura_api.main import app
from aura_api.providers.speech import SpeechRecognitionRequest, SpeechSynthesisRequest
from aura_api.providers.speech.openai import (
    OpenAISpeechRecognitionProvider,
    OpenAISpeechSynthesisProvider,
    SpeechProviderError,
)

SECRET = "sk-test-secret"


def asr(handler) -> OpenAISpeechRecognitionProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAISpeechRecognitionProvider(SECRET, "asr-model", client=client)


def tts(handler) -> OpenAISpeechSynthesisProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAISpeechSynthesisProvider(SECRET, "tts-model", client=client)


class RecognitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_multipart_and_parses_text(self) -> None:
        seen: dict[str, httpx.Request] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["request"] = request
            return httpx.Response(200, json={"text": " hello world "})

        result = await asr(handler).transcribe(
            SpeechRecognitionRequest(
                audio=b"abc", content_type="audio/webm;codecs=opus", locale="en-US"
            )
        )
        request = seen["request"]
        body = request.content
        self.assertEqual(result.text, "hello world")
        self.assertIsNone(result.detected_locale)
        self.assertEqual(str(request.url), "https://api.openai.com/v1/audio/transcriptions")
        self.assertEqual(request.headers["authorization"], f"Bearer {SECRET}")
        self.assertIn(b'name="model"', body)
        self.assertIn(b"asr-model", body)
        self.assertIn(b'name="language"\r\n\r\nen', body)
        self.assertIn(b'filename="audio.webm"', body)
        self.assertIn(b"Content-Type: audio/webm\r\n", body)

    async def test_gpt_transcribe_uses_languages_array_and_reports_detected_locale(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertIn(b'name="languages[]"\r\n\r\nfr', request.content)
            self.assertNotIn(b'name="language"', request.content)
            return httpx.Response(200, json={"text": "bonjour", "languages": [{"code": "fr"}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OpenAISpeechRecognitionProvider(SECRET, "gpt-transcribe", client=client)
        result = await provider.transcribe(
            SpeechRecognitionRequest(audio=b"a", content_type="audio/wav", locale="fr-CA")
        )
        self.assertEqual((result.text, result.detected_locale), ("bonjour", "fr"))

    async def test_empty_or_odd_languages_yield_no_detected_locale(self) -> None:
        req = SpeechRecognitionRequest(audio=b"a", content_type="audio/wav")
        for languages in ([], [{"nope": 1}], "fr", [None]):
            body = {"text": "x", "languages": languages}
            result = await asr(lambda r, b=body: httpx.Response(200, json=b)).transcribe(req)
            self.assertIsNone(result.detected_locale)

    async def test_video_mp4_upload_is_sent_as_mp4(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertIn(b'filename="audio.mp4"', request.content)
            return httpx.Response(200, json={"text": "ok"})

        result = await asr(handler).transcribe(
            SpeechRecognitionRequest(audio=b"a", content_type="video/mp4")
        )
        self.assertEqual(result.text, "ok")

    async def test_every_accepted_route_type_has_an_adapter_mapping(self) -> None:
        from aura_api.providers.speech.openai import _EXTENSIONS
        from aura_api.speech import ACCEPTED_TRANSCRIPTION_MEDIA_TYPES

        self.assertLessEqual(ACCEPTED_TRANSCRIPTION_MEDIA_TYPES, set(_EXTENSIONS))

    async def test_omits_unreducible_locale(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertNotIn(b'name="language"', request.content)
            return httpx.Response(200, json={"text": "x"})

        await asr(handler).transcribe(
            SpeechRecognitionRequest(audio=b"a", content_type="audio/wav", locale="und")
        )

    async def test_upstream_error_hides_body_and_secret(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text=f"bad key {SECRET}")

        with self.assertRaises(SpeechProviderError) as ctx:
            await asr(handler).transcribe(
                SpeechRecognitionRequest(audio=b"a", content_type="audio/wav")
            )
        self.assertNotIn(SECRET, str(ctx.exception))
        self.assertIn("401", str(ctx.exception))

    async def test_transport_error_and_malformed_and_unsupported(self) -> None:
        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"cannot connect {SECRET}")

        req = SpeechRecognitionRequest(audio=b"a", content_type="audio/wav")
        with self.assertRaises(SpeechProviderError) as ctx:
            await asr(boom).transcribe(req)
        self.assertNotIn(SECRET, str(ctx.exception))
        with self.assertRaises(SpeechProviderError):
            await asr(lambda r: httpx.Response(200, json={"nope": 1})).transcribe(req)
        with self.assertRaises(SpeechProviderError):
            await asr(lambda r: httpx.Response(200, text="not json")).transcribe(req)
        with self.assertRaises(SpeechProviderError):
            await asr(lambda r: httpx.Response(200, json={"text": "x"})).transcribe(
                SpeechRecognitionRequest(audio=b"a", content_type="audio/x-unknown")
            )


class UpstreamDiagnosticsTests(unittest.TestCase):
    BODY = "UPSTREAM-BODY-SENTINEL"
    AUDIO = b"AUDIO-BYTES-SENTINEL"

    def _post_with_upstream(self, status: int, request_id: str) -> tuple[httpx.Response, str]:
        env = {k: v for k, v in os.environ.items() if not (k.startswith(("AURA_", "SUPABASE_")) or k in ("SARVAM_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"))}
        env.update(AURA_SPEECH_OPENAI_API_KEY=SECRET, AURA_SPEECH_ASR_MODEL="asr-model")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, text=self.BODY, headers={"x-request-id": request_id})

        with mock.patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            transport = httpx.MockTransport(handler)
            app.state.speech_recognition_provider._client = httpx.AsyncClient(transport=transport)
            with self.assertLogs("aura_api.speech", level="WARNING") as logs:
                response = client.post(
                    "/api/v1/speech/transcriptions",
                    files={"audio": ("a.webm", self.AUDIO, "audio/webm")},
                    data={"locale": "en-US"},
                )
        return response, "\n".join(logs.output)

    def test_upstream_errors_log_status_and_request_id_only(self) -> None:
        for status in (400, 401, 429):
            with self.subTest(status=status):
                response, log = self._post_with_upstream(status, f"req_abc{status}")
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json(), {"detail": "Speech recognition provider failed"})
                self.assertIn(f"status={status}", log)
                self.assertIn(f"request_id=req_abc{status}", log)
                for forbidden in (SECRET, self.BODY, self.AUDIO.decode(), "Bearer", "en-US"):
                    self.assertNotIn(forbidden, log)
                    self.assertNotIn(forbidden, response.text)

    def test_request_id_is_sanitized(self) -> None:
        _, log = self._post_with_upstream(429, "req_1 %s\t{evil}\x7f" + "x" * 300)
        request_id = log.split("request_id=")[1].split()[0]
        self.assertTrue(request_id.startswith("req_1sevil"))
        self.assertLessEqual(len(request_id), 100)
        self.assertNotIn("%", request_id)

    def test_missing_request_id_is_logged_as_dash(self) -> None:
        async def run() -> None:
            provider = asr(lambda r: httpx.Response(401, text=self.BODY))
            with self.assertLogs("aura_api.speech.openai", level="WARNING") as logs:
                with self.assertRaises(SpeechProviderError) as ctx:
                    await provider.transcribe(
                        SpeechRecognitionRequest(audio=b"a", content_type="audio/wav")
                    )
            self.assertIn("status=401 request_id=-", logs.output[0])
            self.assertEqual((ctx.exception.status_code, ctx.exception.request_id), (401, None))

        import asyncio

        asyncio.run(run())


class SynthesisTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_shape_and_audio_result(self) -> None:
        seen: dict[str, httpx.Request] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["request"] = request
            return httpx.Response(200, content=b"MP3DATA")

        result = await tts(handler).synthesize(
            SpeechSynthesisRequest(text="hi", locale="en-US", voice="nova")
        )
        request = seen["request"]
        self.assertEqual(result.audio, b"MP3DATA")
        self.assertEqual(result.content_type, "audio/mpeg")
        self.assertEqual(str(request.url), "https://api.openai.com/v1/audio/speech")
        self.assertEqual(request.headers["authorization"], f"Bearer {SECRET}")
        self.assertEqual(
            request.read(),
            b'{"model":"tts-model","input":"hi","voice":"nova","response_format":"mp3"}',
        )

    async def test_default_voice_and_errors(self) -> None:
        def ok(request: httpx.Request) -> httpx.Response:
            self.assertIn(b'"voice":"alloy"', request.content)
            return httpx.Response(200, content=b"x")

        req = SpeechSynthesisRequest(text="hi", locale="en")
        await tts(ok).synthesize(req)
        with self.assertRaises(SpeechProviderError) as ctx:
            await tts(lambda r: httpx.Response(500, text=SECRET)).synthesize(req)
        self.assertNotIn(SECRET, str(ctx.exception))
        with self.assertRaises(SpeechProviderError):
            await tts(lambda r: httpx.Response(200, content=b"")).synthesize(req)


class ApiWiringTests(unittest.TestCase):
    def _env(self, **values: str) -> mock._patch_dict:
        base = {k: v for k, v in os.environ.items() if not (k.startswith(("AURA_", "SUPABASE_")) or k in ("SARVAM_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"))}
        return mock.patch.dict(os.environ, {**base, **values}, clear=True)

    def test_unconfigured_speech_still_returns_503(self) -> None:
        with self._env(), TestClient(app) as client:
            self.assertIsNone(app.state.speech_recognition_provider)
            self.assertIsNone(app.state.speech_synthesis_provider)
            r = client.post("/api/v1/speech/syntheses", json={"text": "hi", "locale": "en"})
            self.assertEqual(r.status_code, 503)
            r = client.post(
                "/api/v1/speech/transcriptions",
                files={"audio": ("a.webm", b"abc", "audio/webm;codecs=opus")},
            )
            self.assertEqual(r.status_code, 503)

    def test_route_accepts_video_mp4_and_rejects_unsupported_or_oversized(self) -> None:
        env = self._env(AURA_SPEECH_OPENAI_API_KEY=SECRET, AURA_SPEECH_ASR_MODEL="asr-model")
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"text": "hello"})

        with env, TestClient(app) as client:
            transport = httpx.MockTransport(handler)
            app.state.speech_recognition_provider._client = httpx.AsyncClient(transport=transport)
            url = "/api/v1/speech/transcriptions"
            r = client.post(url, files={"audio": ("WhatsApp Audio.mp4", b"abc", "video/mp4")})
            self.assertEqual((r.status_code, r.json()["text"]), (200, "hello"))
            self.assertIn(b'filename="audio.mp4"', seen[0].content)
            for bad in ("video/x-matroska", "text/plain", "audio/x-unknown"):
                r = client.post(url, files={"audio": ("a.bin", b"abc", bad)})
                self.assertEqual(r.status_code, 415, bad)
            big = b"0" * (25 * 1024 * 1024 + 1)
            r = client.post(url, files={"audio": ("a.mp4", big, "video/mp4")})
            self.assertEqual(r.status_code, 413)
            self.assertEqual(len(seen), 1)

    def test_key_without_models_stays_unconfigured(self) -> None:
        with self._env(AURA_SPEECH_OPENAI_API_KEY=SECRET), TestClient(app):
            self.assertIsNone(app.state.speech_recognition_provider)
            self.assertIsNone(app.state.speech_synthesis_provider)

    def test_configured_providers_map_upstream_failure_to_502(self) -> None:
        env = self._env(
            AURA_SPEECH_OPENAI_API_KEY=SECRET,
            AURA_SPEECH_ASR_MODEL="asr-model",
            AURA_SPEECH_TTS_MODEL="tts-model",
        )
        with env, TestClient(app) as client:
            failing = httpx.MockTransport(lambda r: httpx.Response(500, text=SECRET))
            for name in ("speech_recognition_provider", "speech_synthesis_provider"):
                getattr(app.state, name)._client = httpx.AsyncClient(transport=failing)
            r = client.post("/api/v1/speech/syntheses", json={"text": "hi", "locale": "en"})
            self.assertEqual(r.status_code, 502)
            self.assertNotIn(SECRET, r.text)
            r = client.post(
                "/api/v1/speech/transcriptions",
                files={"audio": ("a.webm", b"abc", "audio/webm;codecs=opus")},
            )
            self.assertEqual(r.status_code, 502)
            self.assertEqual(r.json(), {"detail": "Speech recognition provider failed"})

    def test_configured_synthesis_success_returns_audio(self) -> None:
        env = self._env(AURA_SPEECH_OPENAI_API_KEY=SECRET, AURA_SPEECH_TTS_MODEL="tts-model")
        with env, TestClient(app) as client:
            ok = httpx.MockTransport(lambda r: httpx.Response(200, content=b"MP3"))
            app.state.speech_synthesis_provider._client = httpx.AsyncClient(transport=ok)
            r = client.post("/api/v1/speech/syntheses", json={"text": "hi", "locale": "en"})
            self.assertEqual((r.status_code, r.content), (200, b"MP3"))
            self.assertEqual(r.headers["content-type"], "audio/mpeg")


if __name__ == "__main__":
    unittest.main()
