"""Private-mode integration tests against the Flask app."""

from __future__ import annotations

import ipaddress
import json
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from policy import MODE_CONNECTED, MODE_PRIVATE, ChatPolicy, InstallProfile
from security import flask_test_client, register_workspace
from subagents import run_subagent
from registry import ToolRegistry, ToolSpec


def _chunk(content=None, finish=None, tool=None):
    delta = SimpleNamespace(content=content, tool_calls=[tool] if tool else None, reasoning_content=None, reasoning=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish, message=None)], usage=None)


def _tool_delta(name, arguments):
    payload = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name=name, arguments=payload))


def _sse_events(response):
    text = response.get_data(as_text=True)
    events = []
    for block in text.split("\n\n"):
        line = block.strip()
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


class PrivateModeRouteTests(unittest.TestCase):
    def setUp(self):
        from app import app, conversation_db, settings_store

        self.app = app
        self.db = conversation_db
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
        payload = dict(fields or {"name": "mode-test"})
        if str(payload.get("mode") or "").lower() == "connected":
            payload.setdefault("confirm_connected", "1")
        response = self.client.post("/new-conversation", data=payload)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        payload = response.get_json()
        self.created.append(payload["conversation_id"])
        return payload

    def test_new_chat_defaults_private_and_mode_locks_after_message(self):
        created = self._create(name="lock-chat")
        self.assertEqual(created["mode"], "private")
        conversation_id = created["conversation_id"]
        listed = self.client.get("/conversations").get_json()["conversations"]
        match = next(item for item in listed if item["id"] == conversation_id)
        self.assertEqual(match["mode"], "private")

        changed = self.client.post(
            "/conversation-mode",
            data={"conversation_id": conversation_id, "mode": "connected", "confirm_connected": "1"},
        )
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.get_json()["mode"], "connected")

        loaded = self.client.get(f"/load-conversation/{conversation_id}").get_json()
        self.assertEqual(loaded["mode"], "connected")

        self.db.add_message(conversation_id, "user", "hello")
        locked = self.client.post(
            "/conversation-mode",
            data={"conversation_id": conversation_id, "mode": "private"},
        )
        self.assertEqual(locked.status_code, 409)
        self.db.update_conversation_metadata(conversation_id, {"session": {"goal": "keep"}, "mode": "private"})
        self.assertEqual(self.db.conversation_mode(conversation_id), "connected")

    def test_existing_chat_without_mode_is_private(self):
        conversation_id = self.db.create_conversation("legacy")
        self.created.append(conversation_id)
        with self.db.get_connection() as conn:
            conn.execute(
                "UPDATE conversations SET metadata = ? WHERE id = ?",
                (json.dumps({"session": {"goal": "old"}}), conversation_id),
            )
        loaded = self.client.get(f"/load-conversation/{conversation_id}").get_json()
        self.assertEqual(loaded["mode"], "private")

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

    def test_private_process_ignores_remote_base_url(self):
        created = self._create(name="private-url")
        conversation_id = created["conversation_id"]
        self.settings_store.save({"base_url": "http://example.com/v1", "api_key": "secret-key"})
        captured = {}

        class FakeOpenAI:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        def stream(client, settings, messages, use_tools):
            captured["settings_base"] = settings.get("base_url")
            captured["settings_key"] = settings.get("api_key")
            captured["settings_model"] = settings.get("model")
            return [_chunk("local reply", "stop")]

        with patch("app.OpenAI", FakeOpenAI):
            response = self._run_process(conversation_id, "hi", stream)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        from runtime_control import local_base_url

        self.assertEqual(captured.get("base_url"), local_base_url())
        self.assertEqual(captured.get("api_key"), "local")
        self.assertEqual(captured.get("settings_base"), local_base_url())
        self.assertNotEqual(captured.get("settings_key"), "secret-key")
        events = _sse_events(response)
        self.assertTrue(any(event.get("type") == "complete" for event in events))

    def test_private_process_opens_no_non_loopback_socket(self):
        created = self._create(name="socket-chat")
        conversation_id = created["conversation_id"]
        self.settings_store.save({"base_url": "http://example.com/v1"})
        seen = []
        original = socket.socket.connect

        def guarded(sock, address):
            host = address[0] if isinstance(address, tuple) else address
            seen.append(str(host))
            ip = ipaddress.ip_address(str(host).split("%", 1)[0])
            if not ip.is_loopback:
                raise AssertionError(f"non-loopback connect to {host}")
            return original(sock, address)

        def stream(client, settings, messages, use_tools):
            return [_chunk("ok", "stop")]

        with patch("socket.socket.connect", guarded):
            response = self._run_process(conversation_id, "hi", stream)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        for host in seen:
            try:
                ip = ipaddress.ip_address(host.split("%", 1)[0])
            except ValueError:
                self.assertIn(host, {"localhost"})
                continue
            self.assertTrue(ip.is_loopback, host)

    def test_disallowed_tool_emitted_as_text_is_refused(self):
        created = self._create(name="text-tool")
        conversation_id = created["conversation_id"]
        streams = [
            [_chunk('<tool_call>{"name":"web_fetch","arguments":{"url":"https://example.com"}}</tool_call>', "stop")],
            [_chunk("refused", "stop")],
        ]

        def stream(client, settings, messages, use_tools):
            names = [((item.get("function") or {}).get("name")) for item in (settings.get("tool_schemas") or [])]
            self.assertNotIn("web_fetch", names)
            return streams.pop(0) if streams else [_chunk("done", "stop")]

        response = self._run_process(conversation_id, "fetch it", stream)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        events = _sse_events(response)
        results = [event for event in events if event.get("type") == "tool_result"]
        self.assertTrue(results)
        self.assertFalse(results[0]["result"].get("ok", True))
        self.assertTrue(results[0]["result"].get("refused") or "not available" in str(results[0]["result"].get("error")))

    def test_plan_mode_refuses_write_tools(self):
        created = self._create(name="plan-chat")
        conversation_id = created["conversation_id"]
        streams = [
            [_chunk(tool=_tool_delta("write_file", {"path": "a.py", "content": "x"}), finish="tool_calls")],
            [_chunk("planned", "stop")],
        ]

        def stream(client, settings, messages, use_tools):
            names = [((item.get("function") or {}).get("name")) for item in (settings.get("tool_schemas") or [])]
            self.assertNotIn("write_file", names)
            self.assertIn("read_file", names)
            return streams.pop(0) if streams else [_chunk("done", "stop")]

        response = self._run_process(conversation_id, "plan it", stream, extra={"plan_mode": "1"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        events = _sse_events(response)
        results = [event for event in events if event.get("type") == "tool_result"]
        self.assertTrue(results)
        self.assertFalse(results[0]["result"].get("ok", True))

    def test_local_only_install_refuses_connected_mode(self):
        profile = InstallProfile(local_only=True, path="install.json")
        with patch("app.install_profile", return_value=profile), patch(
            "policy.load_install_profile", return_value=profile
        ):
            response = self.client.post("/new-conversation", data={"name": "nope", "mode": "connected"})
            self.assertEqual(response.status_code, 403)
            created = self._create(name="forced-private")
            self.assertEqual(created["mode"], "private")
            settings = self.client.post("/settings", data={"base_url": "http://example.com/v1"})
            self.assertEqual(settings.status_code, 403)
            privacy = self.client.get("/privacy/status", query_string={"conversation_id": created["conversation_id"]})
            self.assertEqual(privacy.status_code, 200)
            payload = privacy.get_json()
            self.assertTrue(payload["install"]["local_only"])
            self.assertTrue(payload["policy"]["private"])
            self.assertTrue(payload["checks"])

    def test_workspace_warning_requires_confirm_for_connected_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            register_workspace(tmp)
            private = self._create(name="priv-ws", workspace_path=tmp, mode="private")
            self.db.record_private_path(str(Path(tmp).resolve()), str(Path(tmp).resolve()), private["conversation_id"])
            connected = self._create(name="conn-ws", workspace_path=tmp, mode="connected")
            loaded = self.client.get(f"/load-conversation/{connected['conversation_id']}").get_json()
            self.assertEqual(loaded["mode"], "connected")
            self.assertTrue(loaded.get("workspace_warning"))
            self.assertTrue(loaded["workspace_warning"]["needed"])

            def stream(client, settings, messages, use_tools):
                return [_chunk("connected", "stop")]

            blocked = self._run_process(connected["conversation_id"], "hi", stream)
            self.assertEqual(blocked.status_code, 409)
            self.assertIn("workspace_warning", blocked.get_json())
            allowed = self._run_process(
                connected["conversation_id"],
                "hi",
                stream,
                extra={"confirm_workspace": "1"},
            )
            self.assertEqual(allowed.status_code, 200, allowed.get_data(as_text=True))

    def test_privacy_status_reports_real_checks(self):
        created = self._create(name="status-chat")
        response = self.client.get("/privacy/status", query_string={"conversation_id": created["conversation_id"]})
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["mode"], "private")
        self.assertIn("sandbox", payload)
        self.assertIn("local_server", payload)
        names = [item["name"] for item in payload["checks"]]
        self.assertIn("local_server", names)
        self.assertIn("sandbox", names)
        for item in payload["checks"]:
            self.assertIn("ok", item)
            self.assertIn("detail", item)


class SubagentPolicyTests(unittest.TestCase):
    def test_subagent_inherits_private_policy(self):
        parent = ToolRegistry()
        parent.register(
            ToolSpec(
                name="read_file",
                description="read",
                parameters={"type": "object", "properties": {}},
                handler=lambda args: {"ok": True, "content": "hi"},
                source="builtin",
                read_only=True,
            )
        )
        parent.register(
            ToolSpec(
                name="web_fetch",
                description="fetch",
                parameters={"type": "object", "properties": {}},
                handler=lambda args: {"ok": True},
                source="web",
                read_only=True,
                network=True,
            )
        )
        seen = {}

        def stream(client, settings, messages, use_tools):
            names = [((item.get("function") or {}).get("name")) for item in (settings.get("tool_schemas") or [])]
            seen["names"] = names
            return [_chunk("summary from child", "stop")]

        policy = ChatPolicy(MODE_PRIVATE)
        result = run_subagent(
            task="inspect",
            client=None,
            settings={"model": "t", "max_tokens": 32, "temperature": 0, "max_tool_rounds": 2},
            parent_policy=policy,
            parent_registry=parent,
            parent_runtime=SimpleNamespace(execute_builtin=lambda name, args: {"ok": True}),
            cancel=None,
            stream_completion=stream,
            execute_tool=lambda name, args: {"ok": True},
        )
        self.assertTrue(result["ok"])
        self.assertTrue(result["private"])
        self.assertEqual(result["policy"], MODE_PRIVATE)
        self.assertIn("read_file", seen["names"])
        self.assertNotIn("web_fetch", seen["names"])
        self.assertNotIn("spawn_agent", seen["names"])
        self.assertIn("summary from child", result["summary"])


if __name__ == "__main__":
    unittest.main()
