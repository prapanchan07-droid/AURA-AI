"""Builds the streaming ASR provider (a single adapter, or the routing layer) from configuration.

All provider-selection configuration is interpreted here and nowhere else.

Environment (names only; values are never logged):

* ``SARVAM_API_KEY``, ``ELEVENLABS_API_KEY``, ``AURA_SPEECH_GEMINI_API_KEY`` +
  ``AURA_SPEECH_GEMINI_MODEL`` - which providers are configured.
* ``AURA_SPEECH_ROUTING_STRATEGY`` - ``auto`` (default), ``elevenlabs_preferred``,
  ``sarvam_preferred``.
* ``AURA_SPEECH_PRIMARY_PROVIDER`` / ``AURA_SPEECH_FALLBACK_PROVIDER`` - explicit order; these
  override the strategy.
* ``AURA_SPEECH_ROUTING_PREFERENCES_FILE`` - optional benchmark-derived per-language ordering.
* ``AURA_SPEECH_STREAMING_PROVIDER`` - legacy: pins exactly one provider (no routing).

Gemini joins the routing only when named as primary/fallback (or when it is the only provider
configured), so existing Sarvam + Gemini setups keep using Sarvam as before.
"""

import logging
import os
from collections.abc import Mapping

from aura_api.providers.speech import (
    SpeechRecognitionProvider,
    SpeechSynthesisProvider,
    elevenlabs_tts,
    gemini_live,
    rest_stt,
    sarvam_stt,
    sarvam_tts,
)
from aura_api.providers.speech.capabilities import (
    elevenlabs_capabilities,
    gemini_capabilities,
    sarvam_capabilities,
)
from aura_api.providers.speech.elevenlabs_stt import (
    DEFAULT_BASE_URL as ELEVENLABS_DEFAULT_BASE_URL,
)
from aura_api.providers.speech.elevenlabs_stt import (
    DEFAULT_MODEL as ELEVENLABS_DEFAULT_MODEL,
)
from aura_api.providers.speech.elevenlabs_stt import ElevenLabsStreamingRecognitionProvider
from aura_api.providers.speech.router import (
    KNOWN_PROVIDERS,
    STRATEGIES,
    AsrRouter,
    Candidate,
    RoutingPolicy,
    load_language_preferences,
)
from aura_api.providers.speech.streaming import StreamingSpeechRecognitionProvider
from aura_api.providers.speech.tts_router import SttRouter, TtsRouter

logger = logging.getLogger("aura_api.speech.factory")


def _env(environ: Mapping[str, str], name: str) -> str:
    return (environ.get(name) or "").strip()


def _choice(environ: Mapping[str, str], name: str, allowed: tuple[str, ...]) -> str:
    value = _env(environ, name).lower()
    if value and value not in allowed:
        raise RuntimeError(f"{name} must be one of {', '.join(allowed)}")
    return value


def _build_all(environ: Mapping[str, str]) -> dict[str, Candidate]:
    """Every provider whose credentials are configured."""
    built: dict[str, Candidate] = {}
    sarvam_key = _env(environ, "SARVAM_API_KEY")
    if sarvam_key:
        mode = _env(environ, "AURA_SPEECH_SARVAM_STT_MODE") or sarvam_stt.DEFAULT_MODE
        built["sarvam"] = Candidate(
            "sarvam",
            sarvam_stt.SarvamStreamingRecognitionProvider(
                api_key=sarvam_key,
                model=_env(environ, "AURA_SPEECH_SARVAM_STT_MODEL") or sarvam_stt.DEFAULT_MODEL,
                mode=mode,
                base_url=_env(environ, "AURA_SPEECH_SARVAM_BASE_URL") or sarvam_stt.DEFAULT_BASE_URL,
            ),
            sarvam_capabilities(mode),
        )
    elevenlabs_key = _env(environ, "ELEVENLABS_API_KEY")
    if elevenlabs_key:
        model = _env(environ, "AURA_SPEECH_ELEVENLABS_MODEL") or ELEVENLABS_DEFAULT_MODEL
        built["elevenlabs"] = Candidate(
            "elevenlabs",
            ElevenLabsStreamingRecognitionProvider(
                api_key=elevenlabs_key,
                model=model,
                base_url=_env(environ, "AURA_SPEECH_ELEVENLABS_BASE_URL")
                or ELEVENLABS_DEFAULT_BASE_URL,
            ),
            elevenlabs_capabilities(model),
        )
    gemini_key = _env(environ, "AURA_SPEECH_GEMINI_API_KEY")
    gemini_model = _env(environ, "AURA_SPEECH_GEMINI_MODEL")
    if gemini_key and gemini_model:
        built["gemini"] = Candidate(
            "gemini",
            gemini_live.GeminiLiveRecognitionProvider(
                api_key=gemini_key,
                model=gemini_model,
                base_url=_env(environ, "AURA_SPEECH_GEMINI_BASE_URL")
                or gemini_live.DEFAULT_BASE_URL,
            ),
            gemini_capabilities(),
        )
    return built


def _models(environ: Mapping[str, str], name: str) -> list[str]:
    return [item.strip() for item in _env(environ, name).split(",") if item.strip()]


def build_recognition_provider(
    openai_provider: SpeechRecognitionProvider | None,
    environ: Mapping[str, str] | None = None,
) -> SpeechRecognitionProvider | None:
    """Batch ASR: OpenAI alone stays unwrapped; with Sarvam or ElevenLabs, a failover router."""
    environ = os.environ if environ is None else environ
    allowed = _models(environ, "AURA_SPEECH_ASR_ALLOWED_MODELS")
    providers: dict[str, SpeechRecognitionProvider] = {}
    if sarvam_key := _env(environ, "SARVAM_API_KEY"):
        providers["sarvam"] = rest_stt.SarvamRecognitionProvider(
            sarvam_key,
            model=_env(environ, "AURA_SPEECH_SARVAM_STT_MODEL") or sarvam_stt.DEFAULT_MODEL,
            mode=_env(environ, "AURA_SPEECH_SARVAM_STT_MODE") or sarvam_stt.DEFAULT_MODE,
            allowed_models=allowed,
        )
    if elevenlabs_key := _env(environ, "ELEVENLABS_API_KEY"):
        providers["elevenlabs"] = rest_stt.ElevenLabsRecognitionProvider(
            elevenlabs_key,
            model=_env(environ, "AURA_SPEECH_ELEVENLABS_STT_MODEL")
            or rest_stt.ELEVENLABS_STT_MODEL,
            allowed_models=allowed,
        )
    if not providers:
        return openai_provider
    if openai_provider is not None:
        providers["openai"] = openai_provider
    return SttRouter(providers)


def build_synthesis_provider(
    openai_provider: SpeechSynthesisProvider | None,
    environ: Mapping[str, str] | None = None,
) -> SpeechSynthesisProvider | None:
    """TTS: OpenAI alone stays unwrapped; with Sarvam or ElevenLabs, a failover router."""
    environ = os.environ if environ is None else environ
    allowed = _models(environ, "AURA_SPEECH_TTS_ALLOWED_MODELS")
    providers: dict[str, SpeechSynthesisProvider] = {}
    if elevenlabs_key := _env(environ, "ELEVENLABS_API_KEY"):
        providers["elevenlabs"] = elevenlabs_tts.ElevenLabsSynthesisProvider(
            elevenlabs_key,
            model=_env(environ, "AURA_SPEECH_ELEVENLABS_TTS_MODEL")
            or elevenlabs_tts.DEFAULT_MODEL,
            voice_id=_env(environ, "AURA_SPEECH_ELEVENLABS_VOICE_ID")
            or elevenlabs_tts.DEFAULT_VOICE_ID,
            allowed_models=allowed,
        )
    if sarvam_key := _env(environ, "SARVAM_API_KEY"):
        providers["sarvam"] = sarvam_tts.SarvamSynthesisProvider(
            sarvam_key,
            model=_env(environ, "AURA_SPEECH_SARVAM_TTS_MODEL") or sarvam_tts.DEFAULT_MODEL,
            allowed_models=allowed,
        )
    if not providers:
        return openai_provider
    if openai_provider is not None:
        providers["openai"] = openai_provider
    return TtsRouter(providers)


def build_streaming_provider(
    environ: Mapping[str, str] | None = None,
) -> StreamingSpeechRecognitionProvider | None:
    """Return the streaming provider, or ``None`` when none is configured (batch fallback)."""
    environ = os.environ if environ is None else environ
    strategy = _choice(environ, "AURA_SPEECH_ROUTING_STRATEGY", STRATEGIES) or "auto"
    primary = _choice(environ, "AURA_SPEECH_PRIMARY_PROVIDER", KNOWN_PROVIDERS) or None
    fallback = _choice(environ, "AURA_SPEECH_FALLBACK_PROVIDER", KNOWN_PROVIDERS) or None
    legacy = _env(environ, "AURA_SPEECH_STREAMING_PROVIDER").lower()
    if legacy not in ("", "auto", *KNOWN_PROVIDERS):
        raise RuntimeError(
            "AURA_SPEECH_STREAMING_PROVIDER must be sarvam, elevenlabs or gemini"
        )

    configured = _build_all(environ)

    if legacy in KNOWN_PROVIDERS:  # legacy pin: exactly one provider, no routing
        candidate = configured.get(legacy)
        if candidate is None:
            logger.warning("Streaming ASR: the pinned provider '%s' is not configured", legacy)
            return None
        return candidate.provider

    named = {name for name in (primary, fallback) if name}
    for name in sorted(named - set(configured)):
        logger.warning("Streaming ASR: '%s' is named in the routing settings but is not configured", name)
    chosen = {
        name: c
        for name, c in configured.items()
        if name != "gemini" or name in named or set(configured) == {"gemini"}
    }
    if not chosen:
        logger.warning(
            "Streaming ASR is not configured (set SARVAM_API_KEY or ELEVENLABS_API_KEY, "
            "or the AURA_SPEECH_GEMINI_* settings)"
        )
        return None
    if len(chosen) == 1:
        if strategy != "auto" or named:
            logger.warning("Streaming ASR routing needs two configured providers; using one")
        return next(iter(chosen.values())).provider

    preferences_file = _env(environ, "AURA_SPEECH_ROUTING_PREFERENCES_FILE")
    policy = RoutingPolicy(
        strategy=strategy,
        primary=primary,
        fallback=fallback,
        language_preferences=load_language_preferences(preferences_file) if preferences_file else None,
    )
    router = AsrRouter(list(chosen.values()), policy)
    logger.info("Streaming ASR routing enabled: providers=%s strategy=%s",
                ",".join(chosen), strategy)
    return router
