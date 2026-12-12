"""Mocked REST TTS adapter formatting, retries, locale routing and failover tests."""

import base64
import json
import unittest

import httpx

from aura_api.providers.speech.elevenlabs_tts import (
    DEFAULT_VOICE_ID,
    EXTENDED_MODEL,
    ElevenLabsSynthesisProvider,
)
from aura_api.providers.speech.sarvam_tts import FALLBACK_MODEL, SarvamSynthesisProvider
from aura_api.providers.speech.tts import SpeechSynthesisRequest
from aura_api.providers.speech.tts_router import TtsRouter


async def no_wait(_: float) -> None:
    return None


class TtsProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_elevenlabs_formatting_and_indic_model_selection(self) -> None:
        requests: list[httpx.Request] = []

        def upstream(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, content=b"mp3-data")

        client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        provider = ElevenLabsSynthesisProvider("el-test-key", client=client)
        result = await provider.synthesize(
            SpeechSynthesisRequest("வணக்கம்", "te-IN", voice=DEFAULT_VOICE_ID)
        )

        self.assertEqual((result.audio, result.content_type), (b"mp3-data", "audio/mpeg"))
        request = requests[0]
        self.assertEqual(request.url.path, f"/v1/text-to-speech/{DEFAULT_VOICE_ID}")
        self.assertEqual(request.headers["xi-api-key"], "el-test-key")
        self.assertEqual(json.loads(request.content), {"text": "வணக்கம்", "model_id": EXTENDED_MODEL})
        await client.aclose()

    async def test_sarvam_formats_request_and_uses_v3_after_rejected_default(self) -> None:
        requests: list[httpx.Request] = []

        def upstream(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if json.loads(request.content)["model"] != FALLBACK_MODEL:
                return httpx.Response(400, json={"error": "deprecated model"})
            return httpx.Response(
                200, json={"audios": [base64.b64encode(b"sarvam-mp3").decode()]}
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        provider = SarvamSynthesisProvider("sv-test-key", client=client)
        result = await provider.synthesize(
            SpeechSynthesisRequest("नमस्ते", "hi-IN", voice="anushka", provider="sarvam")
        )

        self.assertEqual((result.audio, result.content_type), (b"sarvam-mp3", "audio/mpeg"))
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0].headers["api-subscription-key"], "sv-test-key")
        payload = json.loads(requests[1].content)
        self.assertEqual(payload["language_code"], "hi-IN")
        self.assertEqual(payload["model"], FALLBACK_MODEL)
        self.assertEqual(payload["speaker"], "anushka")
        await client.aclose()

    async def test_tts_router_retries_and_fails_over_both_directions(self) -> None:
        attempts = {"eleven": 0, "sarvam": 0}
        mode = {"fail_eleven": True, "fail_sarvam": False}

        def eleven_upstream(_: httpx.Request) -> httpx.Response:
            attempts["eleven"] += 1
            if mode["fail_eleven"]:
                return httpx.Response(503, text="temporary")
            return httpx.Response(200, content=b"eleven-audio")

        def sarvam_upstream(request: httpx.Request) -> httpx.Response:
            attempts["sarvam"] += 1
            if mode["fail_sarvam"]:
                return httpx.Response(503, text="temporary")
            return httpx.Response(
                200, json={"audios": [base64.b64encode(b"sarvam-audio").decode()]}
            )

        eleven_client = httpx.AsyncClient(transport=httpx.MockTransport(eleven_upstream))
        sarvam_client = httpx.AsyncClient(transport=httpx.MockTransport(sarvam_upstream))
        eleven = ElevenLabsSynthesisProvider("el-key", client=eleven_client)
        sarvam = SarvamSynthesisProvider("sv-key", model=FALLBACK_MODEL, client=sarvam_client)
        router = TtsRouter({"elevenlabs": eleven, "sarvam": sarvam}, sleep=no_wait)

        self.assertEqual(router.order("en-US"), ["elevenlabs", "sarvam"])
        self.assertEqual(router.order("ta-IN"), ["sarvam", "elevenlabs"])

        english_result = await router.synthesize(SpeechSynthesisRequest("Hello", "en-US"))
        self.assertEqual(english_result.audio, b"sarvam-audio")
        self.assertEqual(attempts, {"eleven": 2, "sarvam": 1})

        # Now Sarvam fails twice before ElevenLabs succeeds.
        attempts.update(eleven=0, sarvam=0)
        mode.update(fail_eleven=False, fail_sarvam=True)
        english_result = await router.synthesize(SpeechSynthesisRequest("Hello", "ta-IN"))
        self.assertEqual(english_result.audio, b"eleven-audio")
        self.assertEqual(attempts["sarvam"], 2)
        self.assertEqual(attempts["eleven"], 1)
        await eleven_client.aclose()
        await sarvam_client.aclose()


if __name__ == "__main__":
    unittest.main()
