"""Simple checks for the private-mode audit fixes."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from paths import data_root, resource_root
from security import flask_test_client


class AuditFixTests(unittest.TestCase):
    def test_unittest_data_root_is_not_the_repo(self):
        self.assertNotEqual(data_root().resolve(), resource_root().resolve())
        self.assertTrue(data_root().is_dir())

    def test_launcher_follows_llama_port(self):
        import launcher
        from runtime_control import llama_port, local_base_url

        with patch.dict(os.environ, {"LLAMA_PORT": "8099"}):
            self.assertEqual(llama_port(), 8099)
            self.assertEqual(local_base_url(), "http://127.0.0.1:8099/v1")
            self.assertEqual(launcher.model_port(), 8099)
            self.assertEqual(launcher.model_url(), "http://127.0.0.1:8099/v1/models")

    def test_failed_private_send_does_not_lock_mode(self):
        from app import app, conversation_db

        client = flask_test_client(app)
        created = client.post("/new-conversation", data={"name": "audit-lock", "mode": "private"})
        self.assertEqual(created.status_code, 200, created.get_data(as_text=True))
        conversation_id = created.get_json()["conversation_id"]
        try:
            with patch("app.verify_local_server", return_value=(False, "local server missing")):
                failed = client.post(
                    "/process",
                    data={"conversation_id": conversation_id, "prompt": "hello"},
                )
            self.assertEqual(failed.status_code, 503)
            self.assertTrue(conversation_db.conversation_is_empty(conversation_id))
            switched = client.post(
                "/conversation-mode",
                json={"conversation_id": conversation_id, "mode": "connected", "confirm_connected": "1"},
            )
            self.assertEqual(switched.status_code, 200, switched.get_data(as_text=True))
            self.assertEqual(switched.get_json()["mode"], "connected")
        finally:
            conversation_db.delete_conversation(conversation_id)

    def test_connected_chat_requires_the_warning_confirm(self):
        from app import app

        client = flask_test_client(app)
        refused = client.post("/new-conversation", data={"name": "needs-confirm", "mode": "connected"})
        self.assertEqual(refused.status_code, 409, refused.get_data(as_text=True))
        self.assertTrue(refused.get_json().get("needs_connected_confirm"))
        self.assertIn("outside tools and networks", refused.get_json()["error"])

    def test_repo_conversations_db_is_left_alone(self):
        repo_db = resource_root() / "conversations.db"
        if not repo_db.is_file():
            self.skipTest("no local conversations.db")
        before = repo_db.stat().st_mtime_ns
        from app import conversation_db

        conversation_id = conversation_db.create_conversation("audit-isolation")
        conversation_db.delete_conversation(conversation_id)
        self.assertEqual(Path(conversation_db.db_path).resolve().parent, data_root().resolve())
        self.assertEqual(repo_db.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
