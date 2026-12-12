"""Profile adaptation and interrupted-reply context tests."""

import os
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from aura_api.main import app
from aura_api.providers.chat import build_barge_in_block
from aura_api.providers.profile import build_profile_block, update_profile


class ProfileAdaptationTests(unittest.TestCase):
    def test_profile_adapts_tone_word_choice_sentence_style_and_capability(self) -> None:
        messages = [
            "Hey bro, async middleware handles concurrency because the compiler coordinates requests.",
            "Lol dude, polymorphism improves recursion and idempotent code, while refactoring complex APIs.",
            "Bro, a coroutine calls the compiler because async middleware manages concurrency safely.",
        ]
        block = build_profile_block(update_profile(None, messages))

        self.assertIsNotNone(block)
        self.assertIn("Register: casual and friendly", block or "")
        self.assertIn("Vocabulary: advanced", block or "")
        self.assertIn("Sentence structure: comfortable with multi-clause sentences", block or "")
        self.assertIn("Programming: advanced; skip the basics", block or "")
        self.assertNotIn("middleware", block or "")  # profile prompts contain fixed labels only

    def test_formal_beginner_profile_gets_plain_definitions_and_direct_sentences(self) -> None:
        messages = [
            "Kindly explain what is Python for dummies.",
            "Please tell me what is code for dummies.",
            "Thank you, explain what is a function for dummies.",
            (
                "Kindly use plain, common words and short sentences, because "
                "I learn best one simple step at a time."
            ),
        ]
        block = build_profile_block(update_profile(None, messages))

        self.assertIn("Register: polite and formal", block or "")
        self.assertIn("Vocabulary: simple", block or "")
        self.assertIn("Sentence structure: direct and simple", block or "")
        self.assertIn("Programming: new to it; define terms", block or "")


class _ContextCaptureProvider:
    provider_name = "context_capture"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def reply(self, message, locale=None, history=(), context=None, **kwargs):
        self.calls.append(
            {"message": message, "locale": locale, "history": list(history), "context": context}
        )
        return "Reply accepted"


class BargeInContextTests(unittest.TestCase):
    def test_follow_up_and_new_topic_both_receive_defanged_interruption_context(self) -> None:
        env = {
            key: value
            for key, value in os.environ.items()
            if not (
                key.startswith(("AURA_", "SUPABASE_"))
                or key in ("SARVAM_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY")
            )
        }
        env["AURA_USER_PROFILE_ENABLED"] = "false"
        with mock.patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            provider = _ContextCaptureProvider()
            app.state.chat_provider = provider
            app.state.chat_alternatives = {}
            app.state.chat_health = None
            app.state.chat_allowed_models = {}

            previous_reply = "First, open the settings panel and choose a language."
            follow_up = client.post(
                "/api/v1/chat/messages",
                json={
                    "message": "Which language option should I choose?",
                    "is_barge_in": True,
                    "interrupted_reply": previous_reply,
                },
            )
            new_topic = client.post(
                "/api/v1/chat/messages",
                json={
                    "message": "What is the weather in Lima?",
                    "is_barge_in": True,
                    "interrupted_reply": previous_reply,
                    "conversation_id": follow_up.json()["conversation_id"],
                },
            )

        self.assertEqual((follow_up.status_code, new_topic.status_code), (200, 200))
        self.assertEqual(provider.calls[0]["message"], "Which language option should I choose?")
        self.assertEqual(provider.calls[1]["message"], "What is the weather in Lima?")
        self.assertEqual(
            [(turn.role, turn.content) for turn in provider.calls[1]["history"]],
            [("user", "Which language option should I choose?"), ("assistant", "Reply accepted")],
        )
        for call in provider.calls:
            self.assertIn("Answer their new message directly and first", call["context"])
            self.assertIn("only if it is clearly related", call["context"])
            self.assertIn(previous_reply, call["context"])
            self.assertIn("quoted below", call["context"])

    def test_missing_interrupted_reply_still_marks_barge_in(self) -> None:
        block = build_barge_in_block(None, is_barge_in=True)

        self.assertIn("The user interrupted your previous reply", block or "")
        self.assertIn("Answer their new message directly and first", block or "")
        self.assertNotIn("<interrupted_reply>", block or "")


if __name__ == "__main__":
    unittest.main()
