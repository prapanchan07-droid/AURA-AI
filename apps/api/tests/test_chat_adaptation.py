"""Deterministic communication adaptation from stored user-authored turns."""

import unittest

from aura_api.providers.chat import ChatTurn, build_adaptation_block


class AdaptationBlockTests(unittest.TestCase):
    def test_explicit_length_and_language_preferences_are_included(self) -> None:
        block = build_adaptation_block(
            "Explain gravity.",
            [
                ChatTurn("user", "Please keep answers brief."),
                ChatTurn("assistant", "I will do that."),
                ChatTurn("user", "Always reply in Tamil."),
            ],
        )

        self.assertIsNotNone(block)
        self.assertIn("The user asked for brief answers", block or "")
        self.assertIn("The user asked for replies in Tamil", block or "")

    def test_repeated_casual_english_style_ignores_assistant_messages(self) -> None:
        block = build_adaptation_block(
            "Tell me a joke.",
            [
                ChatTurn("user", "Hey bro, how are you?"),
                ChatTurn("assistant", "Kindly provide additional information, sir."),
                ChatTurn("user", "Lol bro, what are you doing?"),
            ],
        )

        self.assertIsNotNone(block)
        self.assertIn("Usual language: English", block or "")
        self.assertIn("Tone: casual", block or "")
        self.assertNotIn("Tone: formal", block or "")

    def test_no_pattern_is_emitted_without_repeated_style_or_stated_preference(self) -> None:
        self.assertIsNone(build_adaptation_block("What is this?"))


if __name__ == "__main__":
    unittest.main()
