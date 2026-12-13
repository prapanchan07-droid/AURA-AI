"""Async Serper (Google results) client.

The key is sent only in the ``X-API-KEY`` header. Keys, queries and results are never logged.
Everything returned by Serper is untrusted web content, so it is cleaned and truncated here.
"""

import asyncio
import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger("aura_api.search")

SEARCH_URL = "https://google.serper.dev/search"
TIMEOUT_SECONDS = 5.0  # for the whole request
MAX_RESULTS = 5
MAX_QUERY_CHARS = 200
_TITLE_CHARS = 120
_SNIPPET_CHARS = 300
_SUMMARY_CHARS = 400
_URL_CHARS = 500
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


class SearchError(RuntimeError):
    """A search failure. Messages carry no key, query or response body."""


@dataclass(frozen=True, slots=True)
class Source:
    title: str
    url: str


@dataclass(frozen=True, slots=True)
class SearchResult:
    title: str
    url: str
    snippet: str


@dataclass(frozen=True, slots=True)
class SearchResponse:
    results: tuple[SearchResult, ...]
    summaries: tuple[str, ...] = ()  # Google's answer box and knowledge graph


def clean_text(value: object, limit: int) -> str:
    """One line without control characters, links or angle brackets, at most ``limit`` long."""
    if not isinstance(value, str):
        return ""
    text = _LINK.sub("", value[: limit * 4])
    text = "".join(
        " " if unicodedata.category(char) == "Cc" or char in "<>" else char for char in text
    )
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"


def clean_query(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:MAX_QUERY_CHARS]


def _safe_url(value: object) -> str:
    """A plain http(s) link without embedded credentials, else an empty string."""
    if not isinstance(value, str) or len(value) > _URL_CHARS or any(c.isspace() for c in value):
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return ""
    return value


def _summaries(data: dict) -> tuple[str, ...]:
    found: list[str] = []
    box = data.get("answerBox")
    if isinstance(box, dict):
        answer = clean_text(box.get("answer") or box.get("snippet"), _SUMMARY_CHARS)
        if answer:
            title = clean_text(box.get("title"), _TITLE_CHARS)
            found.append(f"{title}: {answer}" if title else answer)
    graph = data.get("knowledgeGraph")
    if isinstance(graph, dict):
        parts = [
            clean_text(graph.get("title"), _TITLE_CHARS),
            clean_text(graph.get("type"), _TITLE_CHARS),
            clean_text(graph.get("description"), _SUMMARY_CHARS),
        ]
        if parts[0] and any(parts[1:]):
            found.append(" - ".join(part for part in parts if part))
    return tuple(found)


def parse_response(data: object) -> SearchResponse:
    if not isinstance(data, dict):
        raise SearchError("The search response was malformed")
    results: list[SearchResult] = []
    organic = data.get("organic")
    for item in organic if isinstance(organic, list) else []:
        if not isinstance(item, dict):
            continue
        url = _safe_url(item.get("link"))
        title = clean_text(item.get("title"), _TITLE_CHARS)
        if url and title:
            results.append(
                SearchResult(title, url, clean_text(item.get("snippet"), _SNIPPET_CHARS))
            )
        if len(results) >= MAX_RESULTS:
            break
    return SearchResponse(tuple(results), _summaries(data))


class SerperClient:
    provider_name = "serper"

    def __init__(
        self,
        api_key: str,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ) -> None:
        self._headers = {"X-API-KEY": api_key}
        self._timeout = timeout_seconds
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    @classmethod
    def from_env(cls) -> "SerperClient | None":
        """``None`` when ``SERPER_API_KEY`` is unset: chat then works without search."""
        key = (os.getenv("SERPER_API_KEY") or "").strip()
        return cls(key) if key else None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def search(self, query: str) -> SearchResponse:
        try:
            response = await asyncio.wait_for(
                self._client.post(
                    SEARCH_URL, headers=self._headers, json={"q": query, "num": MAX_RESULTS}
                ),
                self._timeout,
            )
        except (httpx.HTTPError, TimeoutError) as error:
            logger.warning("Web search failed: error=%s", type(error).__name__)
            raise SearchError("The search service could not be reached") from None
        if response.status_code >= 300:
            logger.warning("Web search rejected: status=%d", response.status_code)
            raise SearchError(f"The search service returned HTTP {response.status_code}")
        try:
            return parse_response(response.json())
        except ValueError:
            logger.warning("Web search response was not JSON")
            raise SearchError("The search response was malformed") from None
