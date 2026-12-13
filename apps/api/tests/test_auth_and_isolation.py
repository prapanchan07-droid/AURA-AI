"""Mocked Supabase verification and per-user chat ownership tests."""

import base64
import hashlib
import hmac
import json
import os
import unittest
from unittest import mock
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from aura_api.auth import AuthConfig, AuthError, SupabaseAuth
from aura_api.main import app

SECRET = "test-supabase-jwt-secret-32-bytes-minimum"
PROJECT_URL = "https://unit-test.supabase.co"
USER_A = UUID("f0a290bf-32f1-4af5-97a5-9b3ce8ac8f21")
USER_B = UUID("0aa755d9-4873-4b54-ae45-423a61a17442")
NOW = 1_800_000_000


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_token(
    user_id: UUID = USER_A,
    *,
    secret: str = SECRET,
    algorithm: str = "HS256",
    role: str = "authenticated",
    audience: str = "authenticated",
    expires: int = NOW + 3600,
) -> str:
    header = _b64url(json.dumps({"alg": algorithm, "typ": "JWT"}).encode())
    claims = _b64url(
        json.dumps(
            {
                "sub": str(user_id),
                "aud": audience,
                "role": role,
                "iss": f"{PROJECT_URL}/auth/v1",
                "exp": expires,
            }
        ).encode()
    )
    signed = f"{header}.{claims}".encode()
    signature = hmac.new(secret.encode(), signed, hashlib.sha256).digest()
    return f"{header}.{claims}.{_b64url(signature)}"


def _isolated_env(**values: str) -> mock._patch_dict:
    env = {
        key: value
        for key, value in os.environ.items()
        if not (
            key.startswith(("AURA_", "SUPABASE_"))
            or key
            in (
                "SARVAM_API_KEY",
                "ELEVENLABS_API_KEY",
                "GEMINI_API_KEY",
                "ANTHROPIC_API_KEY",
                "SERPER_API_KEY",
            )
        )
    }
    env.update(values)
    return mock.patch.dict(os.environ, env, clear=True)


class SupabaseAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_hs256_token_checks_signature_claims_and_expiry(self) -> None:
        auth = SupabaseAuth(
            AuthConfig(PROJECT_URL, SECRET, None), clock=lambda: float(NOW)
        )

        self.assertEqual(await auth.user_id(make_token()), USER_A)
        for token in (
            make_token(secret="wrong-secret-that-is-long-enough-to-test-signature"),
            make_token(role="anon"),
            make_token(audience="public"),
            make_token(expires=NOW - 100),
        ):
            with self.subTest(token=token[:18]), self.assertRaises(AuthError):
                await auth.user_id(token)

    async def test_supabase_user_endpoint_verifies_asymmetric_token_without_live_network(self) -> None:
        observed: list[httpx.Request] = []

        def upstream(request: httpx.Request) -> httpx.Response:
            observed.append(request)
            return httpx.Response(
                200, json={"id": str(USER_A), "role": "authenticated", "email": "a@example.test"}
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        auth = SupabaseAuth(
            AuthConfig(PROJECT_URL, None, "public-anon-key"),
            client=client,
            clock=lambda: float(NOW),
        )
        token = make_token(algorithm="ES256")

        self.assertEqual(await auth.user_id(token), USER_A)
        self.assertEqual(str(observed[0].url), f"{PROJECT_URL}/auth/v1/user")
        self.assertEqual(observed[0].headers["apikey"], "public-anon-key")
        self.assertEqual(observed[0].headers["authorization"], f"Bearer {token}")
        await client.aclose()

    async def test_remote_rejection_and_unavailability_are_fixed_auth_errors(self) -> None:
        token = make_token(algorithm="RS256")
        for status, expected_status in ((401, 401), (503, 503)):
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _request, s=status: httpx.Response(s))
            )
            auth = SupabaseAuth(AuthConfig(PROJECT_URL, None, "anon"), client=client,
                                clock=lambda: float(NOW))
            with self.subTest(status=status), self.assertRaises(AuthError) as raised:
                await auth.user_id(token)
            self.assertEqual(raised.exception.status_code, expected_status)
            await client.aclose()


class UserConversationIsolationTests(unittest.TestCase):
    def test_bearer_auth_and_conversation_history_are_scoped_to_user_id(self) -> None:
        env = _isolated_env(
            SUPABASE_URL=PROJECT_URL,
            SUPABASE_JWT_SECRET=SECRET,
            AURA_USER_PROFILE_ENABLED="false",
        )
        with env, TestClient(app) as client:
            missing = client.post("/api/v1/chat/messages", json={"message": "hello"})
            self.assertEqual(missing.status_code, 401)

            token_a = make_token(USER_A)
            token_b = make_token(USER_B)
            headers_a = {"Authorization": f"Bearer {token_a}"}
            headers_b = {"Authorization": f"Bearer {token_b}"}
            created = client.post(
                "/api/v1/chat/messages",
                json={"message": "private for A"},
                headers=headers_a,
            )
            self.assertEqual(created.status_code, 200, created.text)
            conversation_id = created.json()["conversation_id"]

            owner_history = client.get(
                f"/api/v1/chat/conversations/{conversation_id}/messages", headers=headers_a
            )
            self.assertEqual(owner_history.status_code, 200)
            self.assertEqual(owner_history.json()["messages"][0]["content"], "private for A")

            foreign_history = client.get(
                f"/api/v1/chat/conversations/{conversation_id}/messages", headers=headers_b
            )
            foreign_write = client.post(
                "/api/v1/chat/messages",
                json={"message": "attempt to join A", "conversation_id": conversation_id},
                headers=headers_b,
            )
            self.assertEqual(foreign_history.status_code, 404)
            self.assertEqual(foreign_write.status_code, 404)
            self.assertNotIn("private for A", foreign_history.text + foreign_write.text)


if __name__ == "__main__":
    unittest.main()
