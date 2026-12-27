import os
import tempfile
import unittest
from pathlib import Path

from app import app, conversation_db
from paths import data_root
from security import (
    TOKEN_HEADER,
    auth_headers,
    clear_registered_workspaces,
    current_token,
    flask_test_client,
    is_loopback_host_header,
    register_workspace,
    require_loopback_bind,
)


class HostAndTokenTests(unittest.TestCase):
    def setUp(self):
        self.client = flask_test_client(app)
        self.raw = app.test_client()

    def test_loopback_hosts_are_accepted(self):
        for host in ("127.0.0.1", "127.0.0.1:5000", "localhost", "localhost:5000", "[::1]", "[::1]:5000"):
            self.assertTrue(is_loopback_host_header(host), host)
            response = self.raw.get("/", headers={"Host": host})
            self.assertEqual(response.status_code, 200, host)

    def test_non_loopback_host_is_rejected(self):
        response = self.raw.get("/", headers={"Host": "evil.example"})
        self.assertEqual(response.status_code, 403)
        self.assertIn("Host", response.get_json()["error"])

    def test_index_injects_token_and_fetch_wrapper(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn(f'name="codechat-token" content="{current_token()}"', html)
        self.assertIn("token.js", html)
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(response.headers.get("X-Frame-Options"), "DENY")
        csp = response.headers.get("Content-Security-Policy", "")
        self.assertIn("frame-ancestors", csp)
        self.assertIn("default-src 'self'", csp)

    def test_post_without_token_is_rejected(self):
        response = self.raw.post(
            "/new-conversation",
            data={"name": "blocked"},
            headers={"Host": "127.0.0.1"},
        )
        self.assertEqual(response.status_code, 403)

    def test_post_with_wrong_token_is_rejected(self):
        response = self.raw.post(
            "/new-conversation",
            data={"name": "blocked"},
            headers={"Host": "127.0.0.1", TOKEN_HEADER: "not-the-token"},
        )
        self.assertEqual(response.status_code, 403)

    def test_post_with_mismatched_origin_is_rejected(self):
        response = self.raw.post(
            "/new-conversation",
            data={"name": "blocked"},
            headers={
                "Host": "127.0.0.1",
                "Origin": "http://evil.example",
                TOKEN_HEADER: current_token(),
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_post_with_token_and_matching_origin_succeeds(self):
        response = self.raw.post(
            "/new-conversation",
            data={"name": "allowed"},
            headers={
                "Host": "127.0.0.1",
                "Origin": "http://127.0.0.1",
                TOKEN_HEADER: current_token(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("conversation_id", response.get_json())

    def test_auth_headers_helper_exposes_token(self):
        headers = auth_headers()
        self.assertEqual(headers[TOKEN_HEADER], current_token())
        response = self.raw.post("/new-conversation", data={"name": "helper"}, headers=headers)
        self.assertEqual(response.status_code, 200)

    def test_cross_site_file_get_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "secret.txt"
            target.write_text("nope", encoding="utf-8")
            register_workspace(tmp)
            response = self.raw.get(
                "/read-file",
                query_string={"path": str(target)},
                headers={"Host": "127.0.0.1", "Sec-Fetch-Site": "cross-site"},
            )
            self.assertEqual(response.status_code, 403)

    def test_same_origin_file_get_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "notes.txt"
            target.write_text("hello", encoding="utf-8")
            register_workspace(tmp)
            response = self.raw.get(
                "/read-file",
                query_string={"path": str(target)},
                headers={"Host": "127.0.0.1", "Sec-Fetch-Site": "same-origin"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["content"], "hello")


class BindAndWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.client = flask_test_client(app)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.inside = self.root / "inside.txt"
        self.inside.write_text("inside", encoding="utf-8")
        self.outside_dir = tempfile.TemporaryDirectory()
        self.outside = Path(self.outside_dir.name) / "outside.txt"
        self.outside.write_text("outside-secret", encoding="utf-8")
        clear_registered_workspaces()
        register_workspace(str(self.root))

    def tearDown(self):
        self.tmp.cleanup()
        self.outside_dir.cleanup()

    def test_non_loopback_bind_is_refused(self):
        with self.assertRaises(ValueError) as raised:
            require_loopback_bind("0.0.0.0")
        self.assertIn("loopback", str(raised.exception).lower())
        self.assertEqual(require_loopback_bind("127.0.0.1"), "127.0.0.1")
        self.assertEqual(require_loopback_bind("localhost"), "localhost")
        self.assertEqual(require_loopback_bind("::1"), "::1")

    def test_read_file_outside_workspace_is_rejected(self):
        response = self.client.get("/read-file", query_string={"path": str(self.outside)})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("outside-secret", response.get_data(as_text=True))

    def test_browse_outside_workspace_lists_directories_only(self):
        nested = Path(self.outside_dir.name) / "subdir"
        nested.mkdir()
        response = self.client.get("/browse", query_string={"path": self.outside_dir.name})
        self.assertEqual(response.status_code, 200)
        items = response.get_json()["items"]
        names = [item["name"] for item in items]
        self.assertIn("subdir", names)
        self.assertNotIn("outside.txt", names)
        self.assertTrue(all(item["is_dir"] for item in items))

    def test_browse_inside_workspace_lists_files(self):
        response = self.client.get("/browse", query_string={"path": str(self.root)})
        self.assertEqual(response.status_code, 200)
        names = [item["name"] for item in response.get_json()["items"]]
        self.assertIn("inside.txt", names)

    def test_write_file_requires_workspace_and_confines_path(self):
        missing = self.client.post(
            "/write-file",
            json={"path": str(self.inside), "content": "changed"},
        )
        self.assertEqual(missing.status_code, 400)

        outside = self.client.post(
            "/write-file",
            json={
                "path": str(self.outside),
                "content": "pwned",
                "workspace": str(self.root),
            },
        )
        self.assertEqual(outside.status_code, 403)
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "outside-secret")

        inside = self.client.post(
            "/write-file",
            json={
                "path": str(self.inside),
                "content": "changed",
                "workspace": str(self.root),
            },
        )
        self.assertEqual(inside.status_code, 200)
        self.assertEqual(self.inside.read_text(encoding="utf-8"), "changed")

    def test_write_cannot_target_codechat_data_files(self):
        data_dir = data_root()
        register_workspace(str(data_dir))
        target = data_dir / "conversations.db"
        before = target.read_bytes() if target.is_file() else None
        response = self.client.post(
            "/write-file",
            json={
                "path": str(target),
                "content": "not-a-database",
                "workspace": str(data_dir),
            },
        )
        self.assertEqual(response.status_code, 403)
        if before is not None:
            self.assertEqual(target.read_bytes(), before)

        env_path = data_dir / ".env"
        env_before = env_path.read_bytes() if env_path.is_file() else None
        env_response = self.client.post(
            "/write-file",
            json={
                "path": str(env_path),
                "content": "LLM_API_KEY=stolen",
                "workspace": str(data_dir),
            },
        )
        self.assertEqual(env_response.status_code, 403)
        if env_before is None:
            self.assertFalse(env_path.exists())
        else:
            self.assertEqual(env_path.read_bytes(), env_before)

    def test_stage_and_apply_are_confined(self):
        conversation_id = conversation_db.create_conversation("secure", workspace_path=str(self.root))
        register_workspace(str(self.root))
        staged = self.client.post(
            "/stage-change",
            json={
                "conversation_id": conversation_id,
                "path": str(self.outside),
                "content": "pwned",
                "workspace": str(self.root),
            },
        )
        self.assertEqual(staged.status_code, 403)
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "outside-secret")

        ok = self.client.post(
            "/stage-change",
            json={
                "conversation_id": conversation_id,
                "path": str(self.inside),
                "content": "staged",
                "workspace": str(self.root),
            },
        )
        self.assertEqual(ok.status_code, 200)
        change_id = ok.get_json()["change"]["id"]
        applied = self.client.post("/apply-change", json={"change_id": change_id})
        self.assertEqual(applied.status_code, 200)
        self.assertEqual(self.inside.read_text(encoding="utf-8"), "staged")

    def test_workspace_media_outside_workspace_is_rejected(self):
        image = Path(self.outside_dir.name) / "leak.png"
        image.write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
            b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        response = self.client.get("/workspace-media", query_string={"path": str(image)})
        self.assertEqual(response.status_code, 403)

    def test_set_workspace_registers_folder_for_later_reads(self):
        clear_registered_workspaces()
        denied = self.client.get("/read-file", query_string={"path": str(self.inside)})
        self.assertEqual(denied.status_code, 403)
        registered = self.client.post("/set-workspace", data={"workspace_path": str(self.root)})
        self.assertEqual(registered.status_code, 200)
        allowed = self.client.get("/read-file", query_string={"path": str(self.inside)})
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.get_json()["content"], "inside")

    def test_uploads_remain_servable(self):
        upload_dir = data_root() / "uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        uploaded = upload_dir / "phase0-upload.txt"
        uploaded.write_text("uploaded", encoding="utf-8")
        try:
            response = self.client.get("/uploads/phase0-upload.txt")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_data(as_text=True), "uploaded")
            response.close()
        finally:
            if uploaded.exists():
                uploaded.unlink()

    def test_symlink_escape_is_rejected(self):
        link = self.root / "escape.txt"
        try:
            os.symlink(self.outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        response = self.client.get("/read-file", query_string={"path": str(link)})
        self.assertIn(response.status_code, (403, 404))
        self.assertNotIn("outside-secret", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
