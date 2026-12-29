"""Adversarial private-mode, isolation, and local-server regression tests."""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from policy import MODE_CONNECTED, MODE_PRIVATE, ChatPolicy, InstallProfile
from security import flask_test_client, register_workspace


ROOT = Path(__file__).resolve().parents[1]


def _chunk(content=None, finish=None, tool=None):
    delta = SimpleNamespace(
        content=content,
        tool_calls=[tool] if tool else None,
        reasoning_content=None,
        reasoning=None,
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason=finish, message=None)],
        usage=None,
    )


def _tool_delta(name, arguments):
    payload = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name=name, arguments=payload))


def _sse_events(response):
    events = []
    for block in response.get_data(as_text=True).split("\n\n"):
        line = block.strip()
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


class AdversarialClientTests(unittest.TestCase):
    def setUp(self):
        from app import app, conversation_db, harness_db, settings_store

        self.app = app
        self.db = conversation_db
        self.harness_db = harness_db
        self.settings_store = settings_store
        self.client = flask_test_client(app)
        self.created = []
        self._settings_before = settings_store.load()

    def tearDown(self):
        for conversation_id in self.created:
            try:
                self.db.delete_conversation(conversation_id)
            except Exception:
                pass
        self.settings_store.save({
            "base_url": self._settings_before.get("base_url"),
            "api_key": self._settings_before.get("api_key") or "local",
            "model": self._settings_before.get("model"),
        })

    def _create(self, **fields):
        payload = dict(fields or {"name": "adv"})
        if str(payload.get("mode") or "").lower() == "connected":
            payload.setdefault("confirm_connected", "1")
        response = self.client.post("/new-conversation", data=payload)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        payload = response.get_json()
        self.created.append(payload["conversation_id"])
        return payload

    def _run_process(self, conversation_id, prompt, stream_factory, extra=None):
        data = {"conversation_id": conversation_id, "prompt": prompt}
        if extra:
            data.update(extra)
        with patch("app.verify_local_server", return_value=(True, "ok")), patch(
            "agent.stream_completion", side_effect=stream_factory
        ), patch("app.detect_vision", return_value=False), patch(
            "app.detect_video", return_value=False
        ), patch("agent.detect_vision", return_value=False), patch(
            "agent.detect_video", return_value=False
        ):
            response = self.client.post("/process", data=data)
            response.get_data()
        return response

    def test_settings_and_runtime_status_do_not_probe_remote_url_by_default(self):
        self.settings_store.save({"base_url": "http://example.com/v1"})
        hits = []

        def fake_get(self, url, *args, **kwargs):
            hits.append(str(url))
            response = Mock()
            response.ok = False
            response.status_code = 599
            response.json.return_value = {}
            return response

        with patch("runtime_control.requests.Session.get", fake_get):
            settings = self.client.get("/settings")
            runtime = self.client.get("/runtime/status")
        self.assertEqual(settings.status_code, 200)
        self.assertEqual(runtime.status_code, 200)
        remote = [url for url in hits if "example.com" in url]
        self.assertEqual(remote, [], hits)

    def test_local_only_settings_get_does_not_probe_remote_url(self):
        self.settings_store.save({"base_url": "http://example.com/v1"})
        hits = []

        def fake_get(self, url, *args, **kwargs):
            hits.append(str(url))
            response = Mock()
            response.ok = False
            response.status_code = 599
            response.json.return_value = {}
            return response

        profile = InstallProfile(local_only=True, path="install.json")
        with patch("app.install_profile", return_value=profile), patch(
            "policy.load_install_profile", return_value=profile
        ), patch("runtime_control.requests.Session.get", fake_get):
            response = self.client.get("/settings")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any("example.com" in url for url in hits), hits)

    def test_runtime_model_switch_uses_local_server_not_saved_remote_url(self):
        self.settings_store.save({"base_url": "http://example.com/v1"})
        called = {}

        def fake_apply(base_url, model_id, context_window, max_tokens):
            called["base_url"] = base_url
            return {
                "model_alias": "ornith-uncensored",
                "model_id": model_id,
                "context_window": context_window,
            }

        with patch("app.apply_model", side_effect=fake_apply):
            response = self.client.post("/runtime/model", data={"model_id": "ornith-uncensored"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        from runtime_control import local_base_url

        self.assertEqual(called.get("base_url"), local_base_url())

    def test_unc_paths_are_rejected_before_resolve(self):
        unc_file = r"\\example.invalid\share\secret.txt"
        unc_dir = r"\\example.invalid\share"
        seen = []
        real_resolve = Path.resolve

        def tracking_resolve(path_obj, *args, **kwargs):
            text = str(path_obj)
            if text.startswith("\\\\") or text.startswith("//"):
                seen.append(text)
            return real_resolve(path_obj, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            register_workspace(tmp)
            with patch.object(Path, "resolve", tracking_resolve):
                browse = self.client.get("/browse", query_string={"path": unc_dir})
                read = self.client.get("/read-file", query_string={"path": unc_file})
                media = self.client.get(
                    "/workspace-media",
                    query_string={"path": "file://example.invalid/share/pic.png"},
                )
                workspace = self.client.post("/set-workspace", data={"workspace_path": unc_dir})
                from tools import resolve_in_workspace

                with self.assertRaises((ValueError, PermissionError, OSError)):
                    resolve_in_workspace(unc_file, tmp)
        self.assertEqual(seen, [], seen)
        self.assertIn(browse.status_code, (400, 403, 404))
        self.assertIn(read.status_code, (400, 403, 404))
        self.assertIn(media.status_code, (400, 403, 404))
        self.assertIn(workspace.status_code, (400, 403, 404))

    def test_write_file_cannot_clobber_sqlite_sidecars(self):
        from paths import data_root

        data_dir = data_root()
        register_workspace(str(data_dir))
        wal = data_dir / "conversations.db-wal"
        existed = wal.exists()
        before = wal.read_bytes() if existed else None
        try:
            response = self.client.post(
                "/write-file",
                json={
                    "path": str(wal),
                    "content": "pwn-wal",
                    "workspace": str(data_dir),
                },
            )
            self.assertEqual(response.status_code, 403, response.get_data(as_text=True))
            if existed:
                self.assertEqual(wal.read_bytes(), before)
            else:
                self.assertFalse(wal.exists())
        finally:
            if not existed and wal.exists() and wal.read_bytes() == b"pwn-wal":
                wal.unlink()

    def test_workspace_warning_resets_when_folder_changes(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            register_workspace(first)
            register_workspace(second)
            private = self._create(name="priv-second", workspace_path=second, mode="private")
            self.db.record_private_path(
                str(Path(second).resolve()),
                str(Path(second).resolve()),
                private["conversation_id"],
            )
            connected = self._create(name="conn-first", workspace_path=first, mode="connected")
            confirmed = self.client.post(
                "/confirm-workspace",
                data={"conversation_id": connected["conversation_id"]},
            )
            self.assertEqual(confirmed.status_code, 200)
            moved = self.client.post(
                "/set-workspace",
                data={
                    "conversation_id": connected["conversation_id"],
                    "workspace_path": second,
                },
            )
            self.assertEqual(moved.status_code, 200)
            loaded = self.client.get(
                f"/load-conversation/{connected['conversation_id']}"
            ).get_json()
            warning = loaded.get("workspace_warning") or {}
            self.assertTrue(warning.get("needed"), warning)

            def stream(client, settings, messages, use_tools):
                return [_chunk("connected", "stop")]

            blocked = self._run_process(connected["conversation_id"], "hi", stream)
            self.assertEqual(blocked.status_code, 409)
            self.assertIn("workspace_warning", blocked.get_json())

    def test_apply_change_cannot_use_another_chats_pending_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            register_workspace(tmp)
            target = Path(tmp) / "shared.txt"
            target.write_text("orig", encoding="utf-8")
            private = self._create(name="pend-priv", workspace_path=tmp, mode="private")
            staged = self.client.post(
                "/stage-change",
                json={
                    "conversation_id": private["conversation_id"],
                    "path": str(target),
                    "content": "from-private",
                    "workspace": tmp,
                },
            )
            self.assertEqual(staged.status_code, 200, staged.get_data(as_text=True))
            change_id = staged.get_json()["change"]["id"]
            connected = self._create(name="pend-conn", workspace_path=tmp, mode="connected")
            applied = self.client.post(
                "/apply-change",
                json={
                    "change_id": change_id,
                    "conversation_id": connected["conversation_id"],
                },
            )
            self.assertIn(applied.status_code, (403, 404, 409))
            self.assertEqual(target.read_text(encoding="utf-8"), "orig")

    def test_conversation_id_true_is_rejected(self):
        response = self.client.post(
            "/conversation-mode",
            json={"conversation_id": True, "mode": "connected"},
        )
        self.assertEqual(response.status_code, 400, response.get_data(as_text=True))

    def test_mode_cannot_flip_connected_while_run_starts(self):
        created = self._create(name="race-chat", mode="connected")
        conversation_id = created["conversation_id"]
        started = threading.Event()
        release = threading.Event()
        seen = {}

        def slow_verify():
            started.set()
            release.wait(3)
            return True, "ok"

        def stream(client, settings, messages, use_tools):
            seen["mode"] = settings.get("_mode")
            seen["base_url"] = settings.get("base_url")
            return [_chunk("ran", "stop")]

        def run_process():
            with patch("app.verify_local_server", return_value=(True, "ok")), patch(
                "agent.stream_completion", side_effect=stream
            ), patch("app.detect_vision", side_effect=lambda settings: slow_verify() and False), patch(
                "app.detect_video", return_value=False
            ), patch("agent.detect_vision", return_value=False), patch(
                "agent.detect_video", return_value=False
            ):
                response = self.client.post(
                    "/process",
                    data={"conversation_id": conversation_id, "prompt": "hi"},
                )
                response.get_data()
                seen["status"] = response.status_code

        worker = threading.Thread(target=run_process)
        worker.start()
        self.assertTrue(started.wait(3))
        flipped = self.client.post(
            "/conversation-mode",
            data={"conversation_id": conversation_id, "mode": "private"},
        )
        release.set()
        worker.join(5)
        self.assertEqual(flipped.status_code, 409, flipped.get_data(as_text=True))
        self.assertEqual(self.db.conversation_mode(conversation_id), "connected")

    def test_adding_file_context_locks_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            register_workspace(tmp)
            note = Path(tmp) / "note.txt"
            note.write_text("private-bytes", encoding="utf-8")
            chat = self._create(name="files-lock", workspace_path=tmp, mode="private")
            added = self.client.post(
                "/add-file-context",
                data={"conversation_id": chat["conversation_id"], "file_path": str(note)},
            )
            self.assertEqual(added.status_code, 200)
            flipped = self.client.post(
                "/conversation-mode",
                data={"conversation_id": chat["conversation_id"], "mode": "connected", "confirm_connected": "1"},
            )
            self.assertEqual(flipped.status_code, 409)

    def test_native_and_text_web_fetch_are_refused_in_private_chat(self):
        native = self._create(name="native-web")
        streams = [
            [_chunk(tool=_tool_delta("web_fetch", {"url": "https://example.com"}), finish="tool_calls")],
            [_chunk("refused", "stop")],
        ]

        def native_stream(client, settings, messages, use_tools):
            names = [
                ((item.get("function") or {}).get("name"))
                for item in (settings.get("tool_schemas") or [])
            ]
            self.assertNotIn("web_fetch", names)
            return streams.pop(0) if streams else [_chunk("done", "stop")]

        response = self._run_process(native["conversation_id"], "fetch", native_stream)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        results = [event for event in _sse_events(response) if event.get("type") == "tool_result"]
        self.assertTrue(results)
        self.assertFalse(results[0]["result"].get("ok", True))

        text_chat = self._create(name="text-web")
        text_streams = [
            [_chunk('<tool_call>{"name":"web_fetch","arguments":{"url":"https://example.com"}}</tool_call>', "stop")],
            [_chunk("refused", "stop")],
        ]

        def text_stream(client, settings, messages, use_tools):
            return text_streams.pop(0) if text_streams else [_chunk("done", "stop")]

        text_response = self._run_process(text_chat["conversation_id"], "fetch", text_stream)
        text_results = [
            event for event in _sse_events(text_response) if event.get("type") == "tool_result"
        ]
        self.assertTrue(text_results)
        self.assertFalse(text_results[0]["result"].get("ok", True))

    def test_mcp_list_does_not_start_servers(self):
        started = {"n": 0}
        import mcp_client

        original = mcp_client.McpManager._session_for

        def wrapped(manager, *args, **kwargs):
            started["n"] += 1
            return original(manager, *args, **kwargs)

        with patch.object(mcp_client.McpManager, "_session_for", wrapped):
            response = self.client.get("/mcp/servers")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(started["n"], 0)

    def test_private_mcp_approve_does_not_start_without_sandbox(self):
        added = self.client.post(
            "/mcp/add",
            json={
                "name": "adv-fixture",
                "config": {"command": "python", "args": ["-c", "print(1)"]},
            },
        )
        self.assertEqual(added.status_code, 200, added.get_data(as_text=True))
        chat = self._create(name="mcp-priv")
        started = {"n": 0}
        import mcp_client

        original = mcp_client.McpManager._session_for

        def wrapped(manager, *args, **kwargs):
            started["n"] += 1
            return original(manager, *args, **kwargs)

        try:
            with patch.object(mcp_client.McpManager, "_session_for", wrapped):
                response = self.client.post(
                    "/mcp/approve",
                    json={"name": "adv-fixture", "conversation_id": chat["conversation_id"]},
                )
            self.assertIn(response.status_code, (400, 403))
            self.assertEqual(started["n"], 0)
        finally:
            self.client.post("/mcp/remove", json={"name": "adv-fixture"})

    def test_default_startup_open_workspace_and_tool_chat(self):
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        listed = self.client.get("/conversations")
        self.assertEqual(listed.status_code, 200)
        self.assertIn("conversations", listed.get_json())
        with tempfile.TemporaryDirectory() as tmp:
            note = Path(tmp) / "hello.py"
            note.write_text("print('hi')\n", encoding="utf-8")
            chat = self._create(name="ordinary", workspace_path=tmp)
            self.assertEqual(chat["mode"], "private")
            set_ws = self.client.post(
                "/set-workspace",
                data={"conversation_id": chat["conversation_id"], "workspace_path": tmp},
            )
            self.assertEqual(set_ws.status_code, 200)
            streams = [
                [_chunk(tool=_tool_delta("read_file", {"path": "hello.py"}), finish="tool_calls")],
                [_chunk("read it", "stop")],
            ]

            def stream(client, settings, messages, use_tools):
                return streams.pop(0) if streams else [_chunk("done", "stop")]

            response = self._run_process(chat["conversation_id"], "read hello", stream)
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            results = [event for event in _sse_events(response) if event.get("type") == "tool_result"]
            self.assertTrue(results)
            self.assertTrue(results[0]["result"].get("ok"))
            self.assertIn("print", results[0]["result"].get("content") or "")


class DnsRebindingTests(unittest.TestCase):
    def test_private_requests_do_not_connect_after_rebind(self):
        import netguard

        lookups = {"n": 0}

        def dns(host, *args, **kwargs):
            lookups["n"] += 1
            ip = "127.0.0.1" if lookups["n"] == 1 else "8.8.8.8"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

        connected = []

        def track_connect(sock, address):
            connected.append(address)
            raise OSError("blocked-connect")

        policy = ChatPolicy(MODE_PRIVATE)
        with patch("netguard.socket.getaddrinfo", dns), patch(
            "socket.socket.connect", track_connect
        ):
            with self.assertRaises(Exception):
                netguard.request("GET", "http://rebind.test/props", policy, timeout=1)
        public = [
            item for item in connected
            if isinstance(item, tuple) and not ipaddress.ip_address(str(item[0])).is_loopback
        ]
        self.assertEqual(public, [], connected)

    def test_private_httpx_does_not_connect_after_rebind(self):
        import netguard

        lookups = {"n": 0}

        def dns(host, *args, **kwargs):
            lookups["n"] += 1
            ip = "127.0.0.1" if lookups["n"] == 1 else "8.8.8.8"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

        connected = []

        def track_connect(sock, address):
            connected.append(address)
            raise OSError("blocked-connect")

        policy = ChatPolicy(MODE_PRIVATE)
        with patch("netguard.socket.getaddrinfo", dns), patch(
            "socket.socket.connect", track_connect
        ):
            client = netguard.httpx_client(policy)
            try:
                with self.assertRaises(Exception):
                    client.get("http://rebind.test/v1")
            finally:
                client.close()
        public = [
            item for item in connected
            if isinstance(item, tuple) and not ipaddress.ip_address(str(item[0])).is_loopback
        ]
        self.assertEqual(public, [], connected)


class LocalServerMatchTests(unittest.TestCase):
    def test_builtin_ornith_path_matches_start_model_script(self):
        import local_models
        import runtime_control

        catalog = Path(local_models.get_model("ornith-uncensored")["path"])
        script = Path(r"D:\llm\start-model.ps1")
        if not script.is_file():
            self.skipTest("D:\\llm\\start-model.ps1 is not on this machine")
        text = script.read_text(encoding="utf-8")
        self.assertIn(str(catalog), text)
        self.assertTrue(catalog.is_file(), str(catalog))
        response = Mock()
        response.ok = True
        response.status_code = 200
        response.json.return_value = {"model_path": str(catalog)}
        with patch("runtime_control.requests.Session.get", return_value=response):
            ok, detail = runtime_control.verify_local_server()
        self.assertTrue(ok, detail)
        self.assertIn("ornith-uncensored", detail)

    def test_existing_conversations_db_copy_migrates(self):
        from database import ConversationDatabase
        from paths import resource_root

        source = resource_root() / "conversations.db"
        if not source.is_file():
            self.skipTest("conversations.db is local data and is not in the repository")
        with tempfile.TemporaryDirectory() as tmp:
            copy_path = Path(tmp) / "conversations.db"
            shutil.copy2(source, copy_path)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(source) + suffix)
                if sidecar.is_file():
                    shutil.copy2(sidecar, Path(str(copy_path) + suffix))
            db = ConversationDatabase(str(copy_path))
            try:
                with db.get_connection() as conn:
                    tables = {
                        row[0]
                        for row in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        )
                    }
                    self.assertIn("conversations", tables)
                    self.assertIn("private_workspace_paths", tables)
                    row = conn.execute(
                        "SELECT id, metadata FROM conversations WHERE is_deleted = 0 LIMIT 1"
                    ).fetchone()
                if row is not None:
                    mode = db.conversation_mode(int(row["id"]))
                    self.assertIn(mode, ("private", "connected"))
            finally:
                db.close()


class StubScanTests(unittest.TestCase):
    def test_no_leftover_implementation_stubs(self):
        skip = {"venv", "static\\vendor", "static/vendor", "__pycache__", ".git"}
        hits = []
        for path in ROOT.rglob("*"):
            if any(part in skip or part == "vendor" for part in path.parts):
                continue
            if path.suffix.lower() not in {".py", ".js", ".html"}:
                continue
            if path.name.startswith("_probe_") or path.name == "test_adversarial.py":
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for needle in ("TODO implement", "FIXME", "NotImplementedError", "raise NotImplemented"):
                if needle in text and path.name != "test_security.py":
                    hits.append(f"{path.name}:{needle}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
