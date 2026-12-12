"""A per-user communication and capability profile built from the user's own messages.

Only counters are kept: no words, sentences or other message text. The prompt block is assembled
entirely from the fixed labels in this module, so user text cannot reach the system prompt through
it. Heuristics, not a model: vocabulary and structure are judged from Latin-script words only.
"""

import re
from collections.abc import Sequence

from aura_api.providers.chat import _CASUAL, _words

_VERSION = 1
_MIN_MESSAGES = 3  # fewer than this says nothing about a person
_MAX_MESSAGES = 200  # beyond this every counter is halved, so recent habits dominate
_COUNTERS = (
    "messages", "sentences", "words", "latin_words", "long_words", "clauses", "casual", "formal",
)
_SENTENCE_END = re.compile(r"[.!?।]+|\n+")
_FORMAL = re.compile(r"\b(please|kindly|could you|would you|may i|thank you|regards)\b", re.I)
_CLAUSE = re.compile(
    r"\b(because|although|though|whereas|while|which|unless|since|whether|however|therefore)\b",
    re.I,
)
_BEGINNER = re.compile(
    r"\b(what is|what's a|explain like|i'?m new to|beginner|basics of|for dummies)\b", re.I
)

# domain -> (everyday terms, specialist terms). Matched on whole lowercase words.
_DOMAINS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "programming": (
        frozenset("code python javascript java bug function variable html api program".split()),
        frozenset("async mutex recursion polymorphism middleware refactor compiler coroutine "
                  "idempotent concurrency".split()),
    ),
    "data and machine learning": (
        frozenset("data dataset model ai chart training".split()),
        frozenset("gradient transformer embedding regularization overfitting backpropagation "
                  "hyperparameter tokenizer quantization".split()),
    ),
    "mathematics": (
        frozenset("math algebra equation geometry fraction percentage".split()),
        frozenset("integral derivative eigenvalue theorem matrix probability asymptotic".split()),
    ),
    "science": (
        frozenset("physics chemistry biology energy cell atom".split()),
        frozenset("entropy quantum enzyme genome thermodynamics relativity catalyst".split()),
    ),
    "finance": (
        frozenset("money salary bank loan tax invest budget savings".split()),
        frozenset("amortization derivatives liquidity valuation arbitrage annuity ebitda".split()),
    ),
    "health": (
        frozenset("health doctor diet exercise sleep medicine".split()),
        frozenset("hypertension glycemic pharmacokinetics diagnosis metabolism".split()),
    ),
}


def _empty() -> dict:
    return {"version": _VERSION, **dict.fromkeys(_COUNTERS, 0), "domains": {}}


def _clean(profile: object) -> dict:
    """A stored profile with anything unexpected dropped."""
    result = _empty()
    if not isinstance(profile, dict) or profile.get("version") != _VERSION:
        return result
    for key in _COUNTERS:
        if isinstance(profile.get(key), int):
            result[key] = max(profile[key], 0)
    domains = profile.get("domains")
    for name, counts in (domains.items() if isinstance(domains, dict) else ()):
        if name in _DOMAINS and isinstance(counts, dict):
            result["domains"][name] = {
                key: max(counts[key], 0) if isinstance(counts.get(key), int) else 0
                for key in ("hits", "advanced", "beginner")
            }
    return result


def update_profile(profile: object, messages: Sequence[str]) -> dict:
    """``profile`` (or nothing) plus these user messages. Returns a new dict."""
    result = _clean(profile)
    for text in messages:
        words = _words(text)
        if not words:
            continue
        latin = [word for word in words if word.isascii()]
        result["messages"] += 1
        result["sentences"] += max(sum(bool(p.strip()) for p in _SENTENCE_END.split(text)), 1)
        result["words"] += len(words)
        result["latin_words"] += len(latin)
        result["long_words"] += sum(len(word) >= 9 for word in latin)
        result["clauses"] += len(_CLAUSE.findall(text))
        result["casual"] += bool(_CASUAL.intersection(words))
        result["formal"] += bool(_FORMAL.search(text))
        spoken = {word.lower() for word in latin}
        for name, (everyday, specialist) in _DOMAINS.items():
            advanced = bool(spoken & specialist)
            if advanced or spoken & everyday:
                counts = result["domains"].setdefault(
                    name, {"hits": 0, "advanced": 0, "beginner": 0}
                )
                counts["hits"] += 1
                counts["advanced"] += advanced
                counts["beginner"] += bool(_BEGINNER.search(text))
        if result["messages"] > _MAX_MESSAGES:
            for key in _COUNTERS:
                result[key] //= 2
            for counts in result["domains"].values():
                for key in counts:
                    counts[key] //= 2
    return result


def build_profile_block(profile: object) -> str | None:
    """A delimited system-prompt block, or ``None`` when there is too little to go on."""
    data = _clean(profile)
    total = data["messages"]
    if total < _MIN_MESSAGES:
        return None
    lines: list[str] = []
    if data["casual"] >= 0.3 * total and data["casual"] > data["formal"]:
        lines.append("- Register: casual and friendly.")
    elif data["formal"] >= 0.3 * total:
        lines.append("- Register: polite and formal.")
    if data["latin_words"] >= 30:
        share = data["long_words"] / data["latin_words"]
        level = "simple" if share < 0.08 else "advanced" if share > 0.18 else "moderate"
        lines.append(f"- Vocabulary: {level}.")
        if data["clauses"] >= 0.4 * data["sentences"]:
            lines.append("- Sentence structure: comfortable with multi-clause sentences.")
        else:
            lines.append("- Sentence structure: direct and simple.")
    average = data["words"] / max(data["sentences"], 1)
    length = "short" if average <= 8 else "long" if average >= 18 else "medium-length"
    lines.append(f"- Typical sentences: {length}.")
    for name, counts in sorted(data["domains"].items(), key=lambda item: -item[1]["hits"])[:3]:
        hits = counts["hits"]
        if hits < 3:
            continue
        if counts["advanced"] >= 0.35 * hits:
            level = "advanced; skip the basics"
        elif counts["beginner"] >= 0.3 * hits:
            level = "new to it; define terms"
        else:
            level = "familiar"
        lines.append(f"- {name.capitalize()}: {level}.")
    return "\n".join(
        [
            "<user_profile>",
            "Inferred from how this user has written before. Match it, but an explicit request "
            "always wins. Do not mention that you keep a profile.",
            *lines,
            "</user_profile>",
        ]
    )
