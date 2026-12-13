"""Cross-cutting protections: origin policy, request limits and leak-free error handling.

Nothing here logs request bodies, headers, URLs, client addresses or exception messages.
"""

import ipaddress
import logging
import math
import os
import re
import time
from collections import deque
from collections.abc import Callable
from urllib.parse import urlsplit
from uuid import UUID

from starlette.exceptions import HTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("aura_api.security")

DEFAULT_WEB_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
DEFAULT_REQUESTS_PER_MINUTE = 120
DEFAULT_MAX_CONCURRENT = 6
DEFAULT_SEARCHES_PER_MINUTE = 15
MAX_AUDIO_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_MULTIPART_OVERHEAD_BYTES = 64 * 1024  # boundaries, headers and the small form fields
MAX_JSON_BODY_BYTES = 64 * 1024  # 4000 characters of fully escaped text fits comfortably

_CHAT_PATH = "/api/v1/chat/messages"
_SPEECH_PREFIX = "/api/v1/speech/"
_TRANSCRIPTION_PATH = "/api/v1/speech/transcriptions"
_ORIGIN = re.compile(r"^https?://(?:\[[0-9a-f:]+\]|[a-z0-9.-]+)(?::\d{1,5})?$")
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_MAX_TRACKED_CLIENTS = 10_000


def allowed_web_origins(raw: str | None = None) -> list[str]:
    """Exact origins from ``AURA_ALLOWED_WEB_ORIGINS`` (comma-separated), else the local defaults.

    Wildcards, ``null`` and anything that is not ``scheme://host[:port]`` are ignored.
    """
    raw = os.getenv("AURA_ALLOWED_WEB_ORIGINS") if raw is None else raw
    origins: list[str] = []
    for item in (raw or "").split(","):
        origin = item.strip().rstrip("/").lower()
        if not origin:
            continue
        if not _ORIGIN.match(origin):
            logger.warning("Ignoring an invalid entry in AURA_ALLOWED_WEB_ORIGINS")
            continue
        origins.append(origin)
    return origins or list(DEFAULT_WEB_ORIGINS)


class RequestLimiter:
    """Per-client sliding one-minute window and concurrency cap, in this process only."""

    def __init__(
        self,
        per_minute: int = DEFAULT_REQUESTS_PER_MINUTE,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.per_minute = per_minute  # 0 disables
        self.max_concurrent = max_concurrent  # 0 disables
        self._clock = clock
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._active: dict[tuple[str, str], int] = {}

    @classmethod
    def from_env(cls) -> "RequestLimiter":
        def read(name: str, default: int) -> int:
            try:
                return max(0, int(os.getenv(name) or default))
            except ValueError:
                return default

        return cls(
            read("AURA_RATE_LIMIT_PER_MINUTE", DEFAULT_REQUESTS_PER_MINUTE),
            read("AURA_MAX_CONCURRENT_PER_CLIENT", DEFAULT_MAX_CONCURRENT),
        )

    def acquire(self, key: tuple[str, str]) -> int | None:
        """Take a slot. Returns ``None`` when allowed, else seconds to wait before retrying."""
        now = self._clock()
        if len(self._hits) >= _MAX_TRACKED_CLIENTS:
            self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < 60}
        hits = self._hits.setdefault(key, deque())
        while hits and now - hits[0] >= 60:
            hits.popleft()
        if self.max_concurrent and self._active.get(key, 0) >= self.max_concurrent:
            return 1
        if self.per_minute and len(hits) >= self.per_minute:
            return max(1, math.ceil(60 - (now - hits[0])))
        if self.per_minute:
            hits.append(now)
        self._active[key] = self._active.get(key, 0) + 1
        return None

    def release(self, key: tuple[str, str]) -> None:
        remaining = self._active.get(key, 0) - 1
        if remaining > 0:
            self._active[key] = remaining
        else:
            self._active.pop(key, None)


def search_limiter_from_env() -> RequestLimiter:
    """``AURA_SEARCH_RATE_LIMIT_PER_MINUTE`` web searches per user (or client). 0 disables."""
    try:
        per_minute = int(os.getenv("AURA_SEARCH_RATE_LIMIT_PER_MINUTE") or DEFAULT_SEARCHES_PER_MINUTE)
    except ValueError:
        per_minute = DEFAULT_SEARCHES_PER_MINUTE
    return RequestLimiter(per_minute=max(0, per_minute), max_concurrent=0)


def take_search_slot(limiter: RequestLimiter, key: tuple[str, str]) -> bool:
    """Count one search against the caller's quota."""
    if limiter.acquire(key) is not None:
        return False
    limiter.release(key)
    return True


def web_search_permitted(connection: HTTPConnection, user_id: UUID | None) -> bool:
    """Search costs money: it needs a verified user, or, with auth off, a direct local caller.

    A deployment that forgot to configure auth must not spend search credits for the public.
    """
    if user_id is not None:
        return True
    if getattr(connection.app.state, "auth", None) is not None:
        return False
    if "x-forwarded-for" in connection.headers or "forwarded" in connection.headers:
        return False
    try:
        address = ipaddress.ip_address(connection.client.host if connection.client else "")
    except ValueError:
        return False
    return (getattr(address, "ipv4_mapped", None) or address).is_loopback


def search_quota_key(connection: HTTPConnection, user_id: UUID | None) -> tuple[str, str]:
    if user_id is not None:
        return str(user_id), "user"
    return (connection.client.host if connection.client else "unknown"), "client"


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return None


def _origin_allowed(scope: Scope) -> bool:
    """CORS only hides responses, so refuse cross-site writes outright."""
    origin = _header(scope, b"origin")
    if origin is None:  # not a browser cross-origin request
        return True
    if origin in scope["app"].state.allowed_web_origins:
        return True
    # The API's own pages (for example /docs) on a loopback address.
    host = _header(scope, b"host")
    parts = urlsplit(origin)
    return parts.netloc == host and parts.hostname in _LOOPBACK


class RequestGuardMiddleware:
    """Origin check, rate/concurrency limits and streaming body limits for costly routes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        writes = kind == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS")
        if kind != "websocket" and not writes:
            await self.app(scope, receive, send)
            return
        if writes and not _origin_allowed(scope):
            await JSONResponse({"detail": "Origin not allowed"}, 403)(scope, receive, send)
            return
        path = scope["path"]
        if not (path.startswith(_SPEECH_PREFIX) or path.rstrip("/") == _CHAT_PATH):
            await self.app(scope, receive, send)
            return

        state = scope["app"].state
        limiter: RequestLimiter | None = getattr(state, "request_limiter", None)
        client = scope.get("client")  # the peer address; forwarded headers are not trusted
        key = (client[0] if client else "unknown", kind)
        if limiter is not None:
            retry_after = limiter.acquire(key)
            if retry_after is not None:
                if kind == "websocket":
                    await send({"type": "websocket.close", "code": 1013})
                else:
                    response = JSONResponse(
                        {"detail": "Too many requests"},
                        429,
                        headers={"Retry-After": str(retry_after)},
                    )
                    await response(scope, receive, send)
                return
        try:
            if writes:
                await self._limit_body(scope, receive, send)
            else:
                await self.app(scope, receive, send)
        finally:
            if limiter is not None:
                limiter.release(key)

    async def _limit_body(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["path"].rstrip("/") == _TRANSCRIPTION_PATH:
            limit = MAX_AUDIO_UPLOAD_BYTES + MAX_MULTIPART_OVERHEAD_BYTES
            detail = "Audio upload exceeds 25 MiB"
        else:
            limit, detail = MAX_JSON_BODY_BYTES, "Request body is too large"
        declared = _header(scope, b"content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            await JSONResponse({"detail": detail}, 413)(scope, receive, send)
            return
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:  # stops parsing; the rest is never read or stored
                    raise HTTPException(status_code=413, detail=detail)
            return message

        await self.app(scope, limited_receive, send)


class SafeErrorMiddleware:
    """Keep unhandled exceptions, whose messages can quote user data, away from server logs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        started = False

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as error:
            logger.error("Unhandled %s error: type=%s", scope["type"], type(error).__name__)
            if scope["type"] == "websocket":
                try:
                    await send({"type": "websocket.close", "code": 1011})
                except Exception:
                    pass
            elif not started:
                response = JSONResponse({"detail": "Internal server error"}, 500)
                await response(scope, receive, send)


class _DropFrameLogs(logging.Filter):
    """At DEBUG the WebSocket server logs frame contents: transcripts and audio."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.levelno <= logging.DEBUG and str(record.msg).startswith(("< ", "> ")))


def silence_websocket_frame_logs() -> None:
    logging.getLogger("uvicorn.error").addFilter(_DropFrameLogs())
