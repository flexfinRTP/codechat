"""Folder/file picker paths, browse roots, and native-picker fallbacks."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from app import app, settings_store
from attachments import load_saved_upload, save_local_file
from paths import browse_roots, normalize_user_path
from picker import native_picker_available
from security import flask_test_client, register_workspace
from source_roots import parse_source_roots, path_in_source_roots, require_source_path


class PathNormalizeTests(unittest.TestCase):
    def test_strips_quotes_and_expands_home(self):
        home = str(Path.home())
        self.assertEqual(normalize_user_path(f'"{home}"'), home)
        expanded = normalize_user_path("~")
        self.assertEqual(Path(expanded), Path.home())

    def test_windows_drive_letter_gets_slash(self):
        if os.name != "nt":
            self.skipTest("Windows drive letters")
        self.assertEqual(normalize_user_path("C:"), "C:\\")
        self.assertTrue(normalize_user_path("C:/Users").lower().startswith("c:\\users"))

    def test_file_url_becomes_local_path(self):
        target = Path.home().resolve()
        url = target.as_uri()
        normalized = Path(normalize_user_path(url))
        self.assertEqual(normalized, target)

    def test_browse_roots_include_home(self):
        labels = {item["label"] for item in browse_roots()}
        paths = {item["path"] for item in browse_roots()}
        self.assertIn("Home", labels)
        self.assertTrue(any(Path(path).is_dir() for path in paths))


class BrowseAndPickRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = flask_test_client(app)

    def test_drives_include_home(self):
        response = self.client.get("/drives")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        labels = [item["label"] for item in payload["drives"]]
        self.assertIn("Home", labels)
        self.assertIn("native_picker", payload)

    def test_browse_accepts_quoted_and_home_paths(self):
        home = str(Path.home())
        quoted = self.client.get("/browse", query_string={"path": f'"{home}"'})
        self.assertEqual(quoted.status_code, 200, quoted.get_data(as_text=True))
        tilde = self.client.get("/browse", query_string={"path": "~"})
        self.assertEqual(tilde.status_code, 200, tilde.get_data(as_text=True))
        self.assertEqual(Path(tilde.get_json()["path"]), Path(home).resolve())

    def test_browse_file_path_opens_parent_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "notes.txt"
            target.write_text("hello", encoding="utf-8")
            response = self.client.get("/browse", query_string={"path": str(target)})
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            self.assertEqual(Path(response.get_json()["path"]), Path(tmp).resolve())

    def test_set_workspace_accepts_quoted_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            response = self.client.post("/set-workspace", data={"workspace_path": f'"{tmp}"'})
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            self.assertEqual(Path(response.get_json()["workspace_path"]), Path(tmp).resolve())

    def test_native_picker_is_disabled_under_unittest(self):
        self.assertFalse(native_picker_available())
        folder = self.client.post("/pick-folder")
        files = self.client.post("/pick-files")
        self.assertEqual(folder.status_code, 503)
        self.assertEqual(files.status_code, 503)
        self.assertIn("picker", folder.get_json()["error"].lower())
        self.assertIn("picker", files.get_json()["error"].lower())

    def test_windows_picker_is_owned_by_the_app_window(self):
        source = Path(__file__).resolve().parents[1].joinpath("picker.py").read_text(encoding="utf-8")
        self.assertIn("def _windows_dialog_owner(", source)
        self.assertIn('FindWindowW(None, "CodeChat")', source)
        self.assertIn("def _bring_windows_dialog_forward(", source)
        self.assertIn("HWND)(dialog, owner or None)", source)
        self.assertNotIn("HWND)(dialog, None)", source)

    def test_picked_local_file_can_be_staged_and_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "clip-notes.txt"
            source.write_text("picked", encoding="utf-8")
            record = save_local_file(str(source))
            loaded = load_saved_upload(record["id"])
            self.assertEqual(loaded["name"], "clip-notes.txt")
            self.assertEqual(loaded["text"], "picked")
            register_workspace(tmp)


class SourceRootWhitelistTests(unittest.TestCase):
    def setUp(self):
        self.client = flask_test_client(app)
        self.before = settings_store.load().get("source_roots") or ""
        self.allowed = tempfile.TemporaryDirectory()
        self.blocked = tempfile.TemporaryDirectory()
        settings_store.save({"source_roots": self.allowed.name})

    def tearDown(self):
        settings_store.save({"source_roots": self.before})
        self.allowed.cleanup()
        self.blocked.cleanup()

    def test_parse_source_roots_keeps_existing_directories_only(self):
        parsed = parse_source_roots(f"{self.allowed.name}\nC:\\definitely-missing-codechat-root")
        self.assertEqual(parsed, [str(Path(self.allowed.name).resolve())])

    def test_workspace_and_browse_stay_inside_source_roots(self):
        allowed = self.client.post("/set-workspace", data={"workspace_path": self.allowed.name})
        self.assertEqual(allowed.status_code, 200, allowed.get_data(as_text=True))
        blocked = self.client.post("/set-workspace", data={"workspace_path": self.blocked.name})
        self.assertEqual(blocked.status_code, 403)
        self.assertIn("source", blocked.get_json()["error"].lower())
        browse_ok = self.client.get("/browse", query_string={"path": self.allowed.name})
        self.assertEqual(browse_ok.status_code, 200)
        browse_blocked = self.client.get("/browse", query_string={"path": self.blocked.name})
        self.assertEqual(browse_blocked.status_code, 403)

    def test_settings_round_trip_source_roots(self):
        response = self.client.post("/settings", json={"source_roots": self.allowed.name})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        loaded = self.client.get("/settings").get_json()
        self.assertEqual(
            Path(loaded["source_roots"]).resolve(),
            Path(self.allowed.name).resolve(),
        )
        self.assertNotIn("C:\\Appdev", loaded.get("source_roots") or "")

    def test_require_source_path_rejects_outside_folder(self):
        roots = parse_source_roots(self.allowed.name)
        self.assertTrue(path_in_source_roots(self.allowed.name, roots))
        with self.assertRaises(PermissionError):
            require_source_path(self.blocked.name, roots)


if __name__ == "__main__":
    unittest.main()
