"""Cheap freshness check for chat providers that cannot call tools.

A match sends the user's message to the search service, so words that are common in personal talk
("today", "this week") only count when the message also reads like a question or a request.
"""

import re
from datetime import datetime, timezone

_STRONG = re.compile(
    r"\b(?:latest|news|headlines|weather|forecast|price of|prices?|stocks?|scores?|who won"
    r"|release date|exchange rate|election results?|search (?:for|the web|online)|look ?up"
    r"|google)\b",
    re.IGNORECASE,
)
_WEAK = re.compile(
    r"\b(?:today|tonight|yesterday|tomorrow|this (?:week|month|year)|current(?:ly)?|right now"
    r"|recent(?:ly)?|upcoming)\b",
    re.IGNORECASE,
)
_QUESTION = re.compile(
    r"\?|^\s*(?:what|who|when|where|which|how|is|are|was|were|did|does|do|will|can|tell|show"
    r"|give|find|list)\b",
    re.IGNORECASE,
)
# News, weather and price in the Indic languages AURA speaks, plus common romanized forms.
# Matched as substrings because word boundaries do not work with Indic vowel signs.
_INDIC = (
    "செய்தி", "வானிலை", "விலை",  # Tamil
    "వార్తలు", "వాతావరణం", "ధర ",  # Telugu
    "ಸುದ್ದಿ", "ಹವಾಮಾನ", "ಬೆಲೆ",  # Kannada
    "വാർത്ത", "കാലാവസ്ഥ",  # Malayalam
    "समाचार", "ख़बर", "खबर", "मौसम", "कीमत",  # Hindi
)
_ROMANIZED = re.compile(r"\b(?:vaanilai|vanilai|seithi|vilai|mausam|khabar)\b", re.IGNORECASE)


def needs_web_search(message: str, year: int | None = None) -> bool:
    year = year or datetime.now(timezone.utc).year
    if _STRONG.search(message) or _ROMANIZED.search(message):
        return True
    if any(word in message for word in _INDIC):
        return True
    dated = _WEAK.search(message) or re.search(rf"\b{year}\b", message)
    return bool(dated and _QUESTION.search(message))
