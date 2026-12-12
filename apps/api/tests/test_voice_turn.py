"""Mocked end-to-end voice turn: audio -> transcription -> chat reply (no live providers)."""

import os
import unittest
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from aura_api.main import app

SECRET = "sk-test-secret"


class VoiceTurnTests(unittest.TestCase):
    def _env(self) -> mock._patch_dict:
        base = {k: v for k, v in os.environ.items() if not (k.startswith(("AURA_", "SUPABASE_")) or k in ("SARVAM_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"))}
        base.update(AURA_SPEECH_OPENAI_API_KEY=SECRET, AURA_SPEECH_ASR_MODEL="asr-model")
        return mock.patch.dict(os.environ, base, clear=True)

    def test_spoken_question_becomes_user_message_and_gets_reply(self) -> None:
        def upstream(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"text": " What is the weather like? "})

        with self._env(), TestClient(app) as client:
            transport = httpx.MockTransport(upstream)
            app.state.speech_recognition_provider._client = httpx.AsyncClient(transport=transport)

            heard = client.post(
                "/api/v1/speech/transcriptions",
                files={"audio": ("recording.webm", b"abc", "audio/webm;codecs=opus")},
                data={"locale": "en-US"},
            )
            self.assertEqual(heard.status_code, 200)
            question = heard.json()["text"]
            self.assertEqual(question, "What is the weather like?")

            reply = client.post(
                "/api/v1/chat/messages", json={"message": question, "locale": "en-US"}
            )
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.json()["role"], "assistant")
            self.assertIn(question, reply.json()["content"])

            history = client.get(
                f"/api/v1/chat/conversations/{reply.json()['conversation_id']}/messages"
            ).json()["messages"]
            self.assertEqual(
                [(m["role"], m["content"]) for m in history],
                [("user", question), ("assistant", reply.json()["content"])],
            )

    def test_failed_transcription_sends_no_chat_message(self) -> None:
        with self._env(), TestClient(app) as client:
            failing = httpx.MockTransport(lambda r: httpx.Response(401, text="nope"))
            app.state.speech_recognition_provider._client = httpx.AsyncClient(transport=failing)
            r = client.post(
                "/api/v1/speech/transcriptions",
                files={"audio": ("recording.webm", b"abc", "audio/webm")},
            )
            self.assertEqual(r.status_code, 502)
            self.assertEqual(r.json(), {"detail": "Speech recognition provider failed"})
            self.assertNotIn(SECRET, r.text)


if __name__ == "__main__":
    unittest.main()
