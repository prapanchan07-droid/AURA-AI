"""Capability registry for streaming speech-recognition providers.

Each entry records what the provider's own documentation says, and, separately, what has been
verified by AURA's own tests. Nothing here is a quality score: ``documented`` is not a claim that
recognition is accurate, and ``verified`` stays ``False`` until benchmark results exist (see
``apps/api/evals/asr``). The router uses ``documented`` only to decide whether a provider is
*eligible*; ordering between eligible providers comes from configuration and, later, benchmarks.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

# Languages AURA targets, by primary ISO 639-1 subtag.
TARGET_LANGUAGES = ("en", "ta", "te", "kn", "ml")
# Indian languages that provider routing sends to Sarvam first.
INDIC_LANGUAGES = frozenset({"ta", "te", "kn", "ml", "hi"})


@dataclass(frozen=True, slots=True)
class LanguageCapability:
    """What a provider documents for one language (``None`` = not stated in the docs)."""

    documented: bool
    auto_detect: bool | None = None
    code_mixing: bool | None = None
    streaming: bool = True
    #: Set only from a recorded benchmark/manual test, never from documentation or mocks.
    verified: bool = False
    note: str = ""


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    name: str
    languages: Mapping[str, LanguageCapability]
    #: Supports automatic language detection when no language is given (documented).
    auto_detect: bool | None
    #: Where the language list comes from, so readers know how strong "documented" is.
    language_source: str
    notes: tuple[str, ...] = field(default_factory=tuple)
    #: True when the adapter's own ``supports_locale`` is the authority (no static table here).
    defers_to_adapter: bool = False

    def documents(self, primary_language: str | None) -> bool:
        """True when ``primary_language`` (e.g. ``ta``) is documented. ``None`` means auto-detect."""
        if self.defers_to_adapter:
            return True
        if primary_language is None:
            return self.auto_detect is not False
        entry = self.languages.get(primary_language)
        return entry is not None and entry.documented and entry.streaming


def primary_language(locale: str | None) -> str | None:
    """``ta-IN`` -> ``ta``; blank/``auto`` -> ``None`` (automatic detection)."""
    if locale is None:
        return None
    wanted = locale.strip().replace("_", "-").lower()
    if wanted in ("", "auto", "unknown"):
        return None
    return wanted.split("-", 1)[0]


def _all(documented: bool, **kwargs: object) -> dict[str, LanguageCapability]:
    return {lang: LanguageCapability(documented, **kwargs) for lang in TARGET_LANGUAGES}  # type: ignore[arg-type]


def sarvam_capabilities(mode: str = "codemix") -> ProviderCapabilities:
    # Sarvam's realtime docs list en-IN, ta-IN, te-IN, kn-IN, ml-IN and `auto` detection, and a
    # `codemix` mode. Accuracy and detection quality are NOT claimed.
    return ProviderCapabilities(
        name="sarvam",
        languages={
            **_all(True, auto_detect=True, code_mixing=(mode == "codemix")),
            "hi": LanguageCapability(True, auto_detect=True, code_mixing=(mode == "codemix")),
        },
        auto_detect=True,
        language_source="Sarvam realtime speech-to-text documentation (language_code list)",
    )


def elevenlabs_capabilities(model: str = "scribe_v2_realtime") -> ProviderCapabilities:
    # ElevenLabs lists these languages for Scribe in its speech-to-text overview, but the page
    # that would list realtime-specific languages was not available, so realtime coverage is
    # "documented for Scribe", not "documented for realtime". Multilingual mode is described only
    # for Scribe v3 Live, and AURA does not enable it yet, so code-mixing stays unclaimed.
    return ProviderCapabilities(
        name="elevenlabs",
        languages=_all(
            True,
            auto_detect=True,
            code_mixing=None,
            note="Listed for Scribe (overview page); realtime-specific list not confirmed.",
        ),
        auto_detect=True,
        language_source="ElevenLabs speech-to-text overview (Scribe language list)",
        notes=(
            f"model={model}",
            "scribe_v3_live multilingual mode is described in the docs but not enabled or verified.",
        ),
    )


def gemini_capabilities() -> ProviderCapabilities:
    # Gemini's table is large and changes; the adapter itself answers supports_locale(), so the
    # registry defers to it by documenting no per-language entries and no auto-detect claim.
    return ProviderCapabilities(
        name="gemini",
        languages={},
        auto_detect=None,
        language_source="deferred to the Gemini adapter's own language table",
        defers_to_adapter=True,
    )
