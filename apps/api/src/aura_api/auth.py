"""Supabase user verification for conversation routes.

Auth is on when any ``SUPABASE_*`` setting below is present and off when none is. With
``SUPABASE_JWT_SECRET``, HS256 access tokens are verified locally. Otherwise (and for projects that
sign with asymmetric keys) ``SUPABASE_URL`` plus ``SUPABASE_ANON_KEY`` asks Supabase Auth.

Tokens, claims, emails and response bodies are never logged or returned; only fixed reason codes.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

logger = logging.getLogger("aura_api.auth")

_MAX_TOKEN_CHARS = 8192
_LEEWAY_SECONDS = 30
_MIN_SECRET_CHARS = 32


@dataclass(frozen=True, slots=True)
class AuthConfig:
    url: str | None
    jwt_secret: str | None
    anon_key: str | None


def read_auth_config(environ: Mapping[str, str] | None = None) -> AuthConfig | None:
    """The auth settings, or ``None`` when auth is not configured. Never echoes a value."""
    env = os.environ if environ is None else environ
    url = (env.get("SUPABASE_URL") or "").strip().rstrip("/") or None
    secret = (env.get("SUPABASE_JWT_SECRET") or "").strip() or None
    anon_key = (env.get("SUPABASE_ANON_KEY") or "").strip() or None
    if not (url or secret or anon_key):
        return None
    if url:
        parts = urlsplit(url)
        local = parts.hostname in ("localhost", "127.0.0.1")
        scheme_ok = parts.scheme == "https" or (parts.scheme == "http" and local)
        if not (scheme_ok and parts.hostname and not parts.path and not parts.query):
            raise RuntimeError("SUPABASE_URL must be the project origin, https://<ref>.supabase.co")
    if secret and len(secret) < _MIN_SECRET_CHARS:
        raise RuntimeError("SUPABASE_JWT_SECRET is too short to be a Supabase JWT secret")
    if anon_key and not url:
        raise RuntimeError("SUPABASE_URL is required with SUPABASE_ANON_KEY")
    if not secret and not anon_key:
        raise RuntimeError("Supabase auth needs SUPABASE_JWT_SECRET, or SUPABASE_ANON_KEY "
                           "with SUPABASE_URL")
    return AuthConfig(url, secret, anon_key)


class AuthError(Exception):
    def __init__(self, reason: str, status_code: int = 401) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code


def _decode(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def _uuid(value: object) -> UUID:
    try:
        return UUID(str(value))
    except ValueError:
        raise AuthError("no_user") from None


class SupabaseAuth:
    def __init__(
        self,
        config: AuthConfig,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._clock = clock
        self._client = client or httpx.AsyncClient(timeout=10)
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def user_id(self, token: str) -> UUID:
        """The authenticated user's ID, or ``AuthError``."""
        if len(token) > _MAX_TOKEN_CHARS or token.count(".") != 2:
            raise AuthError("malformed")
        head, body, signature = token.split(".")
        try:
            header, claims = json.loads(_decode(head)), json.loads(_decode(body))
            signed = _decode(signature)
            algorithm, expires = header["alg"], float(claims["exp"])
        except (ValueError, KeyError, TypeError, RecursionError):
            raise AuthError("malformed") from None
        # Checked first in both modes, so junk and stale tokens never reach Supabase.
        if algorithm not in ("HS256", "ES256", "RS256"):
            raise AuthError("algorithm")
        if not expires > self._clock() - _LEEWAY_SECONDS:
            raise AuthError("expired")
        secret = self._config.jwt_secret
        if algorithm == "HS256" and secret:
            expected = hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256)
            if not hmac.compare_digest(expected.digest(), signed):
                raise AuthError("signature")
            return self._user_from_claims(claims)
        return await self._ask_supabase(token)

    def _user_from_claims(self, claims: dict) -> UUID:
        audience = claims.get("aud")
        audiences = audience if isinstance(audience, list) else [audience]
        # The public anon key is also a signed JWT; only a signed-in user passes these.
        if claims.get("role") != "authenticated" or "authenticated" not in audiences:
            raise AuthError("not_a_user")
        not_before = claims.get("nbf")
        if isinstance(not_before, (int, float)) and not_before > self._clock() + _LEEWAY_SECONDS:
            raise AuthError("not_yet_valid")
        if self._config.url and claims.get("iss") != f"{self._config.url}/auth/v1":
            raise AuthError("issuer")
        return _uuid(claims.get("sub"))

    async def _ask_supabase(self, token: str) -> UUID:
        url, anon_key = self._config.url, self._config.anon_key
        if not (url and anon_key):
            raise AuthError("algorithm")
        try:
            response = await self._client.get(
                f"{url}/auth/v1/user",
                headers={"apikey": anon_key, "Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError:
            raise AuthError("unreachable", 503) from None
        if response.status_code in (401, 403):
            raise AuthError("rejected")
        if response.status_code != 200:
            raise AuthError("upstream_error", 503)
        try:
            data = response.json()
            role, user = data.get("role"), data.get("id")
        except (ValueError, AttributeError):
            raise AuthError("upstream_error", 503) from None
        if role != "authenticated":
            raise AuthError("not_a_user")
        return _uuid(user)


_bearer = HTTPBearer(auto_error=False, description="Supabase access token")


async def current_user_id(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> UUID | None:
    """The caller's user ID; ``None`` when auth is not configured (single anonymous space)."""
    auth: SupabaseAuth | None = getattr(request.app.state, "auth", None)
    if auth is None:
        return None
    challenge = {"WWW-Authenticate": "Bearer"}
    if credentials is None:
        raise HTTPException(401, "Authentication required", headers=challenge)
    try:
        return await auth.user_id(credentials.credentials)
    except AuthError as error:
        logger.warning("Authentication failed: reason=%s", error.reason)
        if error.status_code == 503:
            raise HTTPException(503, "Authentication is temporarily unavailable") from None
        raise HTTPException(401, "Invalid or expired token", headers=challenge) from None
