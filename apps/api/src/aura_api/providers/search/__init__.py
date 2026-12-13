"""Web search for chat: the Serper client, the intent check and the per-message session."""

from aura_api.providers.search.intent import needs_web_search
from aura_api.providers.search.serper import SearchError, SerperClient, Source
from aura_api.providers.search.session import (
    MAX_SEARCHES_PER_MESSAGE,
    TOOL_NAME,
    SearchSession,
)

__all__ = [
    "MAX_SEARCHES_PER_MESSAGE",
    "TOOL_NAME",
    "SearchError",
    "SearchSession",
    "SerperClient",
    "Source",
    "needs_web_search",
]
