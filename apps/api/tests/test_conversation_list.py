"""Listing and deleting conversations stays scoped to the signed-in user."""

import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

from aura_api.auth import AuthConfig, SupabaseAuth
from aura_api.conversations import title_from_message
from aura_api.main import app
from test_auth_and_isolation import (
    PROJECT_URL,
    SECRET,
    USER_A,
    USER_B,
    _isolated_env,
    make_token,
)

LIST = "/api/v1/chat/conversations"


def _bearer(user_id):
    # Real expiry: the app's verifier uses the real clock.
    return {"Authorization": f"Bearer {make_token(user_id, expires=4_000_000_000)}"}


class ConversationListTests(unittest.TestCase):
    def setUp(self) -> None:
        environment = _isolated_env()
        environment.start()
        self.addCleanup(environment.stop)
        client = TestClient(app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        self.client = client

    def _sign_in_required(self) -> None:
        app.state.auth = SupabaseAuth(AuthConfig(PROJECT_URL, SECRET, None))

    def _say(self, text, headers, conversation_id=None) -> str:
        body = {"message": text}
        if conversation_id:
            body["conversation_id"] = conversation_id
        response = self.client.post("/api/v1/chat/messages", json=body, headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.json()["conversation_id"]

    def _listed(self, headers) -> list[dict]:
        response = self.client.get(LIST, headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.json()["conversations"]

    def test_lists_own_conversations_newest_first_with_titles(self) -> None:
        self._sign_in_required()
        first = self._say("Plan my   week\nplease", _bearer(USER_A))
        second = self._say("Second topic", _bearer(USER_A))
        self._say("Someone else", _bearer(USER_B))
        self._say("follow up", _bearer(USER_A), first)

        listed = self._listed(_bearer(USER_A))

        self.assertEqual([item["conversation_id"] for item in listed], [first, second])
        self.assertEqual(listed[0]["title"], "Plan my week please")
        self.assertEqual(self.client.get(LIST).status_code, 401)

    def test_delete_is_owner_only(self) -> None:
        self._sign_in_required()
        mine = self._say("keep or delete", _bearer(USER_A))

        other = self.client.delete(f"{LIST}/{mine}", headers=_bearer(USER_B))
        self.assertEqual(other.status_code, 404)
        self.assertEqual(self.client.delete(f"{LIST}/{mine}").status_code, 401)
        self.assertEqual(len(self._listed(_bearer(USER_A))), 1)

        deleted = self.client.delete(f"{LIST}/{mine}", headers=_bearer(USER_A))
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(self._listed(_bearer(USER_A)), [])
        history = self.client.get(f"{LIST}/{mine}/messages", headers=_bearer(USER_A))
        self.assertEqual(history.status_code, 404)

    def test_anonymous_listing_never_exposes_conversations(self) -> None:
        self._say("private note", {})
        self.assertEqual(self._listed({}), [])
        self.assertEqual(self.client.delete(f"{LIST}/{uuid4()}").status_code, 404)

    def test_delete_keeps_origin_rules(self) -> None:
        url = f"{LIST}/{uuid4()}"
        refused = self.client.delete(url, headers={"Origin": "https://evil.example"})
        self.assertEqual(refused.status_code, 403)
        preflight = self.client.options(
            url,
            headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "DELETE"},
        )
        self.assertEqual(preflight.status_code, 200)
        self.assertIn("DELETE", preflight.headers["access-control-allow-methods"])

    def test_long_titles_are_shortened(self) -> None:
        title = title_from_message("word " * 100)
        self.assertLessEqual(len(title), 60)
        self.assertTrue(title.endswith("\u2026"))


if __name__ == "__main__":
    unittest.main()
