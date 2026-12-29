"""Prove tests never open the real conversations database."""

from __future__ import annotations

import unittest
from pathlib import Path

from paths import data_root, isolate_test_data, resource_root


class DatabaseIsolationTests(unittest.TestCase):
    def test_imports_use_throwaway_data_root(self):
        isolate_test_data()
        from app import conversation_db
        from attachments import UPLOAD_DIR

        repo = resource_root().resolve()
        isolated = data_root().resolve()
        repo_db = (repo / "conversations.db").resolve()
        used_db = Path(conversation_db.db_path).resolve()

        self.assertNotEqual(isolated, repo)
        self.assertEqual(used_db.parent, isolated)
        self.assertNotEqual(used_db, repo_db)
        self.assertEqual(Path(UPLOAD_DIR).resolve().parent, isolated)
        self.assertFalse(str(used_db).startswith(str(repo_db)))


if __name__ == "__main__":
    unittest.main()
