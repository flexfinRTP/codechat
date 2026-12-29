"""Server-side workspace recents persist, prune, and dedupe."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import app
from security import flask_test_client
from workspace_recents import snapshot, workspace_key


class WorkspaceRecentsRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = flask_test_client(app)
        self.first = tempfile.TemporaryDirectory()
        self.second = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.first.cleanup()
        self.second.cleanup()

    def test_recents_persist_dedupe_and_prune_missing(self):
        first = str(Path(self.first.name).resolve())
        second = str(Path(self.second.name).resolve())
        opened = self.client.post("/set-workspace", data={"workspace_path": first})
        self.assertEqual(opened.status_code, 200, opened.get_data(as_text=True))
        slash_variant = first.replace("\\", "/")
        remembered = self.client.post(
            "/workspace-recents",
            json={"action": "remember", "path": slash_variant},
        )
        self.assertEqual(remembered.status_code, 200, remembered.get_data(as_text=True))
        payload = remembered.get_json()
        keys = [workspace_key(path) for path in payload["recents"]]
        self.assertEqual(keys.count(workspace_key(first)), 1)

        self.client.post("/set-workspace", data={"workspace_path": second})
        listed = self.client.get("/workspace-recents").get_json()
        self.assertEqual(workspace_key(listed["last_workspace"]), workspace_key(second))
        self.assertEqual(workspace_key(listed["recents"][0]), workspace_key(second))

        missing = str(Path(self.first.name) / "gone-temp-folder")
        gone = Path(self.first.name)
        self.first.cleanup()
        self.first = tempfile.TemporaryDirectory()
        pruned = self.client.get("/workspace-recents").get_json()
        self.assertFalse(gone.exists())
        pruned_keys = [workspace_key(path) for path in pruned["recents"]]
        self.assertNotIn(workspace_key(first), pruned_keys)
        self.assertNotEqual(workspace_key(pruned.get("last_workspace") or ""), workspace_key(first))
        self.assertFalse(snapshot([missing])["exists"].get(workspace_key(missing), True))

    def test_remove_hides_recent_without_requiring_folder(self):
        first = str(Path(self.first.name).resolve())
        self.client.post("/set-workspace", data={"workspace_path": first})
        removed = self.client.post("/workspace-recents", json={"action": "remove", "path": first})
        self.assertEqual(removed.status_code, 200, removed.get_data(as_text=True))
        payload = removed.get_json()
        self.assertNotIn(workspace_key(first), [workspace_key(path) for path in payload["recents"]])
        self.assertIn(workspace_key(first), payload["closed"])
        restored = self.client.post("/workspace-recents", json={"action": "remember", "path": first})
        self.assertEqual(restored.status_code, 200, restored.get_data(as_text=True))
        self.assertIn(workspace_key(first), [workspace_key(path) for path in restored.get_json()["recents"]])


if __name__ == "__main__":
    unittest.main()
