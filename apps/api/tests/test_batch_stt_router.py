"""Mocked batch STT routing and failover across Sarvam and ElevenLabs."""

import unittest

import httpx

from aura_api.providers.speech.asr import SpeechRecognitionRequest
from aura_api.providers.speech.rest_stt import (
    ElevenLabsRecognitionProvider,
    SarvamRecognitionProvider,
)
from aura_api.providers.speech.tts_router import SttRouter


async def no_wait(_: float) -> None:
    return None


class BatchSttRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_indian_locale_prefers_sarvam_and_falls_back_to_elevenlabs(self) -> None:
        calls = {"sarvam": 0, "elevenlabs": 0}

        def sarvam_upstream(_: httpx.Request) -> httpx.Response:
            calls["sarvam"] += 1
            return httpx.Response(503, text="busy")

        def eleven_upstream(_: httpx.Request) -> httpx.Response:
            calls["elevenlabs"] += 1
            return httpx.Response(
                200, json={"text": "fallback transcript", "language_code": "ta"}
            )

        sarvam_client = httpx.AsyncClient(transport=httpx.MockTransport(sarvam_upstream))
        eleven_client = httpx.AsyncClient(transport=httpx.MockTransport(eleven_upstream))
        router = SttRouter(
            {
                "sarvam": SarvamRecognitionProvider("sv-key", client=sarvam_client),
                "elevenlabs": ElevenLabsRecognitionProvider("el-key", client=eleven_client),
            },
            sleep=no_wait,
        )
        request = SpeechRecognitionRequest(b"RIFF-audio", "audio/wav", locale="ta-IN")

        self.assertEqual(router.order(request.locale), ["sarvam", "elevenlabs"])
        result = await router.transcribe(request)

        self.assertEqual((result.text, result.detected_locale), ("fallback transcript", "ta"))
        self.assertEqual(calls, {"sarvam": 2, "elevenlabs": 1})
        await sarvam_client.aclose()
        await eleven_client.aclose()

    async def test_non_indian_locale_prefers_elevenlabs_and_falls_back_to_sarvam(self) -> None:
        calls = {"sarvam": 0, "elevenlabs": 0}

        def eleven_upstream(_: httpx.Request) -> httpx.Response:
            calls["elevenlabs"] += 1
            return httpx.Response(503, text="busy")

        def sarvam_upstream(_: httpx.Request) -> httpx.Response:
            calls["sarvam"] += 1
            return httpx.Response(
                200, json={"transcript": "Sarvam transcript", "language_code": "en-IN"}
            )

        sarvam_client = httpx.AsyncClient(transport=httpx.MockTransport(sarvam_upstream))
        eleven_client = httpx.AsyncClient(transport=httpx.MockTransport(eleven_upstream))
        router = SttRouter(
            {
                "sarvam": SarvamRecognitionProvider("sv-key", client=sarvam_client),
                "elevenlabs": ElevenLabsRecognitionProvider("el-key", client=eleven_client),
            },
            sleep=no_wait,
        )
        request = SpeechRecognitionRequest(b"RIFF-audio", "audio/wav", locale="en-US")

        self.assertEqual(router.order(request.locale), ["elevenlabs", "sarvam"])
        result = await router.transcribe(request)

        self.assertEqual((result.text, result.detected_locale), ("Sarvam transcript", "en-IN"))
        self.assertEqual(calls, {"sarvam": 1, "elevenlabs": 2})
        await sarvam_client.aclose()
        await eleven_client.aclose()


if __name__ == "__main__":
    unittest.main()
