"""Streaming ASR provider selection from configuration (no network, no real keys)."""

import json
import tempfile
import unittest
from pathlib import Path

from aura_api.providers.speech.elevenlabs_stt import ElevenLabsStreamingRecognitionProvider
from aura_api.providers.speech.factory import build_streaming_provider
from aura_api.providers.speech.gemini_live import GeminiLiveRecognitionProvider
from aura_api.providers.speech.router import AsrRouter
from aura_api.providers.speech.sarvam_stt import SarvamStreamingRecognitionProvider

SARVAM = {"SARVAM_API_KEY": "sv-key"}
ELEVEN = {"ELEVENLABS_API_KEY": "el-key"}
GEMINI = {"AURA_SPEECH_GEMINI_API_KEY": "g-key", "AURA_SPEECH_GEMINI_MODEL": "g-model"}


def names(router: AsrRouter, locale=None) -> list[str]:
    return [c.name for c in router.candidate_order(locale)[0]]


class FactoryTests(unittest.TestCase):
    def test_nothing_configured(self) -> None:
        self.assertIsNone(build_streaming_provider({}))

    def test_single_providers_stay_unwrapped_for_backward_compatibility(self) -> None:
        self.assertIsInstance(build_streaming_provider(SARVAM), SarvamStreamingRecognitionProvider)
        self.assertIsInstance(build_streaming_provider(ELEVEN), ElevenLabsStreamingRecognitionProvider)
        self.assertIsInstance(build_streaming_provider(GEMINI), GeminiLiveRecognitionProvider)

    def test_sarvam_plus_gemini_still_means_sarvam_only(self) -> None:
        self.assertIsInstance(
            build_streaming_provider({**SARVAM, **GEMINI}), SarvamStreamingRecognitionProvider
        )

    def test_two_providers_enable_auto_routing_with_sarvam_first(self) -> None:
        router = build_streaming_provider({**SARVAM, **ELEVEN})
        self.assertIsInstance(router, AsrRouter)
        self.assertEqual(names(router), ["sarvam", "elevenlabs"])
        self.assertEqual(router.describe()["strategy"], "auto")

    def test_strategies(self) -> None:
        env = {**SARVAM, **ELEVEN}
        eleven = build_streaming_provider({**env, "AURA_SPEECH_ROUTING_STRATEGY": "elevenlabs_preferred"})
        self.assertEqual(names(eleven), ["elevenlabs", "sarvam"])
        sarvam = build_streaming_provider({**env, "AURA_SPEECH_ROUTING_STRATEGY": "sarvam_preferred"})
        self.assertEqual(names(sarvam), ["sarvam", "elevenlabs"])

    def test_explicit_primary_and_fallback_override_the_strategy(self) -> None:
        router = build_streaming_provider(
            {**SARVAM, **ELEVEN, "AURA_SPEECH_ROUTING_STRATEGY": "sarvam_preferred",
             "AURA_SPEECH_PRIMARY_PROVIDER": "elevenlabs", "AURA_SPEECH_FALLBACK_PROVIDER": "sarvam"}
        )
        self.assertEqual(names(router), ["elevenlabs", "sarvam"])

    def test_gemini_joins_routing_only_when_named(self) -> None:
        env = {**SARVAM, **ELEVEN, **GEMINI}
        self.assertEqual(names(build_streaming_provider(env)), ["sarvam", "elevenlabs"])
        named = build_streaming_provider({**env, "AURA_SPEECH_FALLBACK_PROVIDER": "gemini"})
        self.assertEqual(names(named), ["gemini", "sarvam", "elevenlabs"])  # explicit head first

    def test_legacy_pin_selects_exactly_one_provider(self) -> None:
        env = {**SARVAM, **ELEVEN, **GEMINI, "AURA_SPEECH_STREAMING_PROVIDER": "gemini"}
        self.assertIsInstance(build_streaming_provider(env), GeminiLiveRecognitionProvider)
        env["AURA_SPEECH_STREAMING_PROVIDER"] = "elevenlabs"
        self.assertIsInstance(build_streaming_provider(env), ElevenLabsStreamingRecognitionProvider)
        self.assertIsNone(build_streaming_provider({"AURA_SPEECH_STREAMING_PROVIDER": "sarvam"}))

    def test_named_but_unconfigured_provider_is_ignored_with_a_warning(self) -> None:
        with self.assertLogs("aura_api.speech.factory", level="WARNING") as logs:
            provider = build_streaming_provider({**SARVAM, "AURA_SPEECH_PRIMARY_PROVIDER": "elevenlabs"})
        self.assertIsInstance(provider, SarvamStreamingRecognitionProvider)
        self.assertNotIn("sv-key", "\n".join(logs.output))

    def test_invalid_settings_fail_fast_without_echoing_values(self) -> None:
        for name in ("AURA_SPEECH_ROUTING_STRATEGY", "AURA_SPEECH_PRIMARY_PROVIDER",
                     "AURA_SPEECH_FALLBACK_PROVIDER", "AURA_SPEECH_STREAMING_PROVIDER"):
            with self.assertRaises(RuntimeError, msg=name):
                build_streaming_provider({**SARVAM, name: "bogus"})

    def test_elevenlabs_model_is_configurable_and_validated(self) -> None:
        provider = build_streaming_provider({**ELEVEN, "AURA_SPEECH_ELEVENLABS_MODEL": "scribe_v3_live"})
        self.assertEqual(provider._model, "scribe_v3_live")
        self.assertEqual(build_streaming_provider(ELEVEN)._model, "scribe_v2_realtime")
        with self.assertRaises(ValueError):
            build_streaming_provider({**ELEVEN, "AURA_SPEECH_ELEVENLABS_MODEL": "scribe_v9"})

    def test_benchmark_preferences_file_changes_only_that_language(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prefs.json"
            path.write_text(json.dumps({"language_preferences": {"kn": ["elevenlabs", "sarvam"]}}))
            router = build_streaming_provider(
                {**SARVAM, **ELEVEN, "AURA_SPEECH_ROUTING_PREFERENCES_FILE": str(path)}
            )
        self.assertEqual(names(router, "kn-IN"), ["elevenlabs", "sarvam"])
        self.assertEqual(names(router, "ta-IN"), ["sarvam", "elevenlabs"])

    def test_unreadable_preferences_file_fails_fast(self) -> None:
        with self.assertRaises(RuntimeError):
            build_streaming_provider(
                {**SARVAM, **ELEVEN, "AURA_SPEECH_ROUTING_PREFERENCES_FILE": "does-not-exist.json"}
            )


if __name__ == "__main__":
    unittest.main()
