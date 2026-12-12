"""Shared HTTP plumbing for the REST speech adapters: sanitized errors and logs."""

import logging

import httpx

from aura_api.providers.speech.openai import SpeechProviderError, _safe_request_id

logger = logging.getLogger("aura_api.speech.http")


class SpeechHttpClient:
    """Posts to one vendor. Never logs or raises keys, bodies, audio or text."""

    def __init__(
        self,
        vendor: str,
        headers: dict[str, str],
        base_url: str,
        timeout_seconds: float,
        client: httpx.AsyncClient | None,
    ) -> None:
        self._vendor = vendor
        self._headers = headers
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _post(self, path: str, **kwargs: object) -> httpx.Response:
        try:
            response = await self._client.post(
                f"{self._base_url}{path}", headers=self._headers, **kwargs
            )
        except httpx.HTTPError as error:
            logger.warning("%s speech request failed: error=%s", self._vendor, type(error).__name__)
            raise SpeechProviderError(
                f"{self._vendor} request failed", transient=True
            ) from None
        if response.status_code >= 400:
            request_id = _safe_request_id(response.headers.get("x-request-id"))
            logger.warning(
                "%s speech request rejected: status=%d request_id=%s",
                self._vendor,
                response.status_code,
                request_id or "-",
            )
            raise SpeechProviderError(
                f"{self._vendor} returned HTTP {response.status_code}",
                status_code=response.status_code,
                request_id=request_id,
            )
        return response
