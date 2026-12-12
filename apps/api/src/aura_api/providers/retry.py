"""Bounded retry with exponential backoff for transient upstream failures."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx

TRANSIENT_STATUS_CODES = frozenset({429, 502, 503, 504})

T = TypeVar("T")


def is_transient(error: Exception) -> bool:
    """Rate limiting, gateway errors and network failures or timeouts are worth another try."""
    if getattr(error, "transient", False):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in TRANSIENT_STATUS_CODES
    if isinstance(error, (httpx.TransportError, TimeoutError)):
        return True
    return getattr(error, "status_code", None) in TRANSIENT_STATUS_CODES


async def with_retry(
    call: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay_seconds: float = 0.5,
    max_delay_seconds: float = 4.0,
    budget_seconds: float = 30.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """Run ``call``, retrying transient failures. No new attempt starts once the budget is spent."""
    started = time.monotonic()
    attempt = 1
    while True:
        try:
            return await call()
        except Exception as error:
            spent = time.monotonic() - started >= budget_seconds
            if attempt >= attempts or spent or not is_transient(error):
                raise
        await sleep(min(base_delay_seconds * 2 ** (attempt - 1), max_delay_seconds))
        attempt += 1
