"""Policy, netguard, registry, and permissions tests. DNS is mocked; no external network."""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

import httpx

import netguard
import permissions
import policy
import registry
from policy import (
    MODE_CONNECTED,
    MODE_PRIVATE,
    ChatPolicy,
    InstallProfile,
    PolicyError,
)


def _addrinfo(ip: str, port: int = 0):
    parsed = ip.split("%", 1)[0]
    if ":" in parsed:
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (parsed, port, 0, 0))]
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (parsed, port))]


class FakeDNS:
    def __init__(self, mapping):
        self.mapping = {key.lower(): value for key, value in mapping.items()}

    def __call__(self, host, port, family=0, type=0, proto=0, flags=0):
        hostname = str(host).strip("[]").lower()
        if hostname in self.mapping:
            records = self.mapping[hostname]
            if isinstance(records, str):
                records = [records]
            result = []
            for ip in records:
                result.extend(_addrinfo(ip, port or 0))
            return result
        try:
            ip = hostname
            socket.inet_pton(socket.AF_INET, ip)
            return _addrinfo(ip, port or 0)
        except OSError:
            pass
        try:
            socket.inet_pton(socket.AF_INET6, ip)
            return _addrinfo(ip, port or 0)
        except OSError:
            pass
        raise socket.gaierror(socket.EAI_NONAME, "mocked DNS miss")


PRIVATE = ChatPolicy(MODE_PRIVATE)
CONNECTED = ChatPolicy(MODE_CONNECTED)
LOCAL_ONLY = ChatPolicy(MODE_PRIVATE, local_only_install=True)


class InstallProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_is_not_local_only(self):
        profile = policy.load_install_profile(self.data_dir)
        self.assertFalse(profile.local_only)
        self.assertEqual(profile.path, str(self.data_dir / "install.json"))

    def test_valid_false_and_true(self):
        path = self.data_dir / "install.json"
        path.write_text('{"local_only": false}', encoding="utf-8")
        self.assertFalse(policy.load_install_profile(self.data_dir).local_only)
        path.write_text('{"local_only": true}', encoding="utf-8")
        self.assertTrue(policy.load_install_profile(self.data_dir).local_only)

    def test_invalid_and_unreadable_fail_closed(self):
        path = self.data_dir / "install.json"
        path.write_text("{not json", encoding="utf-8")
        self.assertTrue(policy.load_install_profile(self.data_dir).local_only)
        path.write_text("[]", encoding="utf-8")
        self.assertTrue(policy.load_install_profile(self.data_dir).local_only)
        path.write_text('{"local_only": "yes"}', encoding="utf-8")
        self.assertTrue(policy.load_install_profile(self.data_dir).local_only)
        path.write_text("{}", encoding="utf-8")
        self.assertTrue(policy.load_install_profile(self.data_dir).local_only)

    def test_write_and_refuse_to_clear_without_force(self):
        written = policy.write_install_profile(True, self.data_dir)
        self.assertTrue(written.local_only)
        with self.assertRaises(PolicyError):
            policy.write_install_profile(False, self.data_dir)
        self.assertTrue(policy.load_install_profile(self.data_dir).local_only)
        cleared = policy.write_install_profile(False, self.data_dir, force=True)
        self.assertFalse(cleared.local_only)

    def test_write_rejects_non_bool(self):
        with self.assertRaises(PolicyError):
            policy.write_install_profile(1, self.data_dir)


class ChatPolicyTests(unittest.TestCase):
    def test_unknown_mode_becomes_private(self):
        chat = ChatPolicy("cloud")
        self.assertEqual(chat.mode, MODE_PRIVATE)
        self.assertTrue(chat.is_private)

    def test_local_only_forces_private_and_blocks_remote(self):
        chat = ChatPolicy(MODE_CONNECTED, local_only_install=True)
        self.assertEqual(chat.mode, MODE_PRIVATE)
        self.assertTrue(chat.is_private)
        self.assertFalse(chat.allows_remote_network)
        self.assertFalse(chat.allows_web_tools)
        self.assertFalse(chat.allows_remote_model)
        self.assertFalse(chat.allows_remote_mcp)

    def test_connected_allows_remote(self):
        self.assertFalse(CONNECTED.is_private)
        self.assertTrue(CONNECTED.allows_remote_network)
        self.assertTrue(CONNECTED.allows_web_tools)
        self.assertTrue(CONNECTED.allows_remote_model)
        self.assertTrue(CONNECTED.allows_remote_mcp)

    def test_policy_for_missing_unknown_and_local_only(self):
        open_profile = InstallProfile(False, "x")
        locked = InstallProfile(True, "x")
        self.assertEqual(policy.policy_for(None, open_profile).mode, MODE_PRIVATE)
        self.assertEqual(policy.policy_for({}, open_profile).mode, MODE_PRIVATE)
        self.assertEqual(policy.policy_for({"mode": "weird"}, open_profile).mode, MODE_PRIVATE)
        self.assertEqual(policy.policy_for({"mode": "connected"}, open_profile).mode, MODE_CONNECTED)
        locked_policy = policy.policy_for({"mode": "connected"}, locked)
        self.assertTrue(locked_policy.is_private)
        self.assertTrue(locked_policy.local_only_install)

    def test_resolve_new_chat_mode_defaults_private(self):
        open_profile = InstallProfile(False, "x")
        locked = InstallProfile(True, "x")
        self.assertEqual(policy.resolve_new_chat_mode(None, open_profile), MODE_PRIVATE)
        self.assertEqual(policy.resolve_new_chat_mode("nope", open_profile), MODE_PRIVATE)
        self.assertEqual(policy.resolve_new_chat_mode("connected", open_profile), MODE_CONNECTED)
        self.assertEqual(policy.resolve_new_chat_mode("connected", locked), MODE_PRIVATE)

    def test_stricter_prefers_private_and_local_only(self):
        mixed = policy.stricter(PRIVATE, CONNECTED)
        self.assertTrue(mixed.is_private)
        both_open = policy.stricter(CONNECTED, CONNECTED)
        self.assertFalse(both_open.is_private)
        locked = policy.stricter(CONNECTED, LOCAL_ONLY)
        self.assertTrue(locked.local_only_install)
        self.assertTrue(locked.is_private)


class NetguardHostTests(unittest.TestCase):
    def test_literal_loopback_and_mapped(self):
        self.assertTrue(netguard.is_loopback_host("127.0.0.1"))
        self.assertTrue(netguard.is_loopback_host("::1"))
        self.assertTrue(netguard.is_loopback_host("[::1]"))
        self.assertFalse(netguard.is_loopback_host("8.8.8.8"))
        self.assertFalse(netguard.is_loopback_host(""))

    def test_dns_all_addresses_must_be_loopback(self):
        dns = FakeDNS(
            {
                "localhost": ["127.0.0.1", "::1"],
                "split.example": ["127.0.0.1", "8.8.8.8"],
                "remote.example": ["1.1.1.1"],
            }
        )
        with patch("netguard.socket.getaddrinfo", dns):
            self.assertTrue(netguard.is_loopback_host("localhost"))
            self.assertFalse(netguard.is_loopback_host("split.example"))
            self.assertFalse(netguard.is_loopback_host("remote.example"))
            self.assertFalse(netguard.is_loopback_host("missing.example"))

    def test_loopback_url_requires_http_and_loopback_host(self):
        dns = FakeDNS({"localhost": ["127.0.0.1"]})
        with patch("netguard.socket.getaddrinfo", dns):
            self.assertTrue(netguard.is_loopback_url("http://127.0.0.1:8080/v1"))
            self.assertTrue(netguard.is_loopback_url("https://localhost/"))
            self.assertFalse(netguard.is_loopback_url("http://example.com/"))
            self.assertFalse(netguard.is_loopback_url("ftp://127.0.0.1/"))
            self.assertFalse(netguard.is_loopback_url("http://user:pass@127.0.0.1/"))


class NetguardCheckTests(unittest.TestCase):
    def test_check_url_scheme_userinfo_and_private_loopback(self):
        dns = FakeDNS({"localhost": ["127.0.0.1"], "example.com": ["1.1.1.1"]})
        with patch("netguard.socket.getaddrinfo", dns):
            self.assertEqual(
                netguard.check_url("http://127.0.0.1:9/v1", PRIVATE),
                "http://127.0.0.1:9/v1",
            )
            self.assertEqual(
                netguard.check_url("https://example.com/v1", CONNECTED),
                "https://example.com/v1",
            )
            with self.assertRaises(PolicyError):
                netguard.check_url("https://example.com/v1", PRIVATE)
            with self.assertRaises(PolicyError):
                netguard.check_url("file:///tmp/x", CONNECTED)
            with self.assertRaises(PolicyError):
                netguard.check_url("http://user@127.0.0.1/", PRIVATE)
            with self.assertRaises(PolicyError):
                netguard.check_url("http://example.com/", LOCAL_ONLY)

    def test_check_public_url_connected_only_and_blocks_special_ranges(self):
        dns = FakeDNS(
            {
                "ok.example": ["1.1.1.1"],
                "loop.example": ["127.0.0.1"],
                "lan.example": ["192.168.1.9"],
                "link.example": ["169.254.1.1"],
                "meta.example": ["169.254.169.254"],
                "multi.example": ["224.0.0.1"],
                "reserved.example": ["240.0.0.1"],
                "mixed.example": ["1.1.1.1", "10.0.0.2"],
                "cgnat.example": ["100.64.0.1"],
                "mapped.example": ["::ffff:127.0.0.1"],
            }
        )
        with patch("netguard.socket.getaddrinfo", dns):
            self.assertEqual(
                netguard.check_public_url("https://ok.example/page", CONNECTED),
                "https://ok.example/page",
            )
            with self.assertRaises(PolicyError):
                netguard.check_public_url("https://ok.example/page", PRIVATE)
            for host in (
                "loop.example",
                "lan.example",
                "link.example",
                "meta.example",
                "multi.example",
                "reserved.example",
                "mixed.example",
                "cgnat.example",
                "mapped.example",
            ):
                with self.assertRaises(PolicyError, msg=host):
                    netguard.check_public_url(f"https://{host}/", CONNECTED)


class _RecordingHandler(BaseHTTPRequestHandler):
    hits = []

    def log_message(self, format, *args):
        return

    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        type(self).hits.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            }
        )

    def do_GET(self):
        self._record()
        path = urlparse(self.path).path
        if path == "/set-cookie":
            self.send_response(200)
            self.send_header("Set-Cookie", "session=secret")
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"cookie-set")
            return
        if path == "/echo-cookie":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write((self.headers.get("Cookie") or "").encode("utf-8"))
            return
        if path == "/redirect-local":
            self.send_response(302)
            self.send_header("Location", "/final")
            self.end_headers()
            return
        if path == "/redirect-remote":
            self.send_response(302)
            self.send_header("Location", "http://example.com/stolen")
            self.end_headers()
            return
        if path == "/redirect-other-loopback":
            host = self.headers.get("Host") or "127.0.0.1"
            port = host.split(":")[-1]
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{port}/final")
            self.end_headers()
            return
        if path == "/final":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            auth = self.headers.get("Authorization") or ""
            self.wfile.write(f"final:{auth}".encode("utf-8"))
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        self.do_GET()


class NetguardRequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _RecordingHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _RecordingHandler.hits = []

    def test_private_loopback_get_succeeds(self):
        response = netguard.request("GET", self.base + "/ok", PRIVATE, timeout=5)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "ok")

    def test_private_refuses_remote_without_connecting(self):
        dns = FakeDNS({"example.com": ["1.1.1.1"]})
        with patch("netguard.socket.getaddrinfo", dns):
            with self.assertRaises(PolicyError):
                netguard.request("GET", "http://example.com/", PRIVATE, timeout=5)

    def test_no_cookie_persistence_across_calls(self):
        first = netguard.request("GET", self.base + "/set-cookie", PRIVATE, timeout=5)
        self.assertEqual(first.status_code, 200)
        second = netguard.request("GET", self.base + "/echo-cookie", PRIVATE, timeout=5)
        self.assertEqual(second.text, "")

    def test_manual_redirect_rechecked_and_followed_on_loopback(self):
        dns = FakeDNS({"localhost": ["127.0.0.1"]})
        with patch("netguard.socket.getaddrinfo", dns):
            response = netguard.request(
                "GET", self.base + "/redirect-local", PRIVATE, timeout=5
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "final:")
        self.assertEqual(len(response.history), 1)

    def test_private_redirect_to_remote_is_refused(self):
        dns = FakeDNS({"example.com": ["1.1.1.1"]})
        with patch("netguard.socket.getaddrinfo", dns):
            with self.assertRaises(PolicyError):
                netguard.request("GET", self.base + "/redirect-remote", PRIVATE, timeout=5)

    def test_authorization_dropped_on_cross_host_redirect(self):
        dns = FakeDNS({"localhost": ["127.0.0.1"]})
        with patch("netguard.socket.getaddrinfo", dns):
            response = netguard.request(
                "GET",
                self.base + "/redirect-other-loopback",
                PRIVATE,
                timeout=5,
                headers={"Authorization": "Bearer secret-token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "final:")
        self.assertTrue(_RecordingHandler.hits)
        first = _RecordingHandler.hits[0]
        self.assertEqual(first["headers"].get("authorization"), "Bearer secret-token")
        last = _RecordingHandler.hits[-1]
        self.assertNotIn("authorization", last["headers"])

    def test_max_redirects(self):
        with self.assertRaises(PolicyError):
            netguard.request(
                "GET",
                self.base + "/redirect-local",
                PRIVATE,
                timeout=5,
                max_redirects=0,
            )

    def test_public_only_verifies_peer_and_blocks_rebinding(self):
        dns = FakeDNS({"public.example": ["1.1.1.1"]})
        fake = SimpleNamespace(
            status_code=200,
            headers={},
            history=[],
            raw=None,
            _codechat_peer_ip="127.0.0.1",
            close=lambda: None,
        )

        def fake_request(self, method, url, **kwargs):
            return fake

        with patch("netguard.socket.getaddrinfo", dns), patch(
            "requests.Session.request", fake_request
        ):
            with self.assertRaises(PolicyError) as ctx:
                netguard.request(
                    "GET",
                    "http://public.example/page",
                    CONNECTED,
                    public_only=True,
                    timeout=5,
                )
        self.assertIn("rebinding", str(ctx.exception).lower())

    def test_public_only_accepts_matching_public_peer(self):
        dns = FakeDNS({"public.example": ["1.1.1.1"]})
        fake = SimpleNamespace(
            status_code=200,
            headers={},
            history=[],
            raw=None,
            text="ok",
            _codechat_peer_ip="1.1.1.1",
            close=lambda: None,
        )

        def fake_request(self, method, url, **kwargs):
            self.trust_env_seen = self.trust_env
            fake_request.trust_env = self.trust_env
            return fake

        with patch("netguard.socket.getaddrinfo", dns), patch(
            "requests.Session.request", fake_request
        ):
            response = netguard.request(
                "GET",
                "http://public.example/page",
                CONNECTED,
                public_only=True,
                timeout=5,
            )
        self.assertIs(response, fake)
        self.assertFalse(fake_request.trust_env)

    def test_private_session_disables_trust_env(self):
        seen = {}
        original = requests_session_request = __import__("requests").Session.request

        def wrapped(self, method, url, **kwargs):
            seen["trust_env"] = self.trust_env
            return original(self, method, url, **kwargs)

        with patch("requests.Session.request", wrapped):
            netguard.request("GET", self.base + "/ok", PRIVATE, timeout=5)
        self.assertFalse(seen["trust_env"])


class HttpxClientTests(unittest.TestCase):
    def test_private_client_flags_and_hook(self):
        dns = FakeDNS({"example.com": ["1.1.1.1"]})
        with patch("netguard.socket.getaddrinfo", dns):
            client = netguard.httpx_client(PRIVATE)
            try:
                self.assertFalse(client.trust_env)
                self.assertFalse(client.follow_redirects)
                request = httpx.Request("GET", "http://example.com/v1")
                with self.assertRaises(PolicyError):
                    for hook in client.event_hooks["request"]:
                        hook(request)
                loopback = httpx.Request("GET", "http://127.0.0.1:9/v1")
                for hook in client.event_hooks["request"]:
                    hook(loopback)
            finally:
                client.close()

    def test_connected_client_allows_remote_after_scheme_check(self):
        dns = FakeDNS({"example.com": ["1.1.1.1"]})
        with patch("netguard.socket.getaddrinfo", dns):
            client = netguard.httpx_client(CONNECTED)
            try:
                request = httpx.Request("GET", "https://example.com/v1")
                for hook in client.event_hooks["request"]:
                    hook(request)
                bad = httpx.Request("GET", "ftp://example.com/v1")
                with self.assertRaises(PolicyError):
                    for hook in client.event_hooks["request"]:
                        hook(bad)
            finally:
                client.close()


def _handler(args):
    return {"ok": True, "args": args}


def _spec(**kwargs):
    defaults = dict(
        name="read_file",
        description="read",
        parameters={"type": "object"},
        handler=_handler,
        source="builtin",
        read_only=True,
        network=False,
    )
    defaults.update(kwargs)
    return registry.ToolSpec(**defaults)


class RegistryTests(unittest.TestCase):
    def test_register_rejects_duplicate_and_invalid_names(self):
        tools = registry.ToolRegistry()
        tools.register(_spec())
        with self.assertRaises(PolicyError):
            tools.register(_spec())
        with self.assertRaises(PolicyError):
            tools.register(_spec(name="bad name"))
        with self.assertRaises(PolicyError):
            tools.register(_spec(name="x" * 65))
        with self.assertRaises(PolicyError):
            tools.register(_spec(name="ok_tool", source="plugin"))

    def test_available_filters_network_web_and_plan_mode(self):
        tools = registry.ToolRegistry()
        tools.extend(
            [
                _spec(name="read_file", read_only=True),
                _spec(name="write_file", read_only=False),
                _spec(name="fetch_url", source="web", network=True, read_only=True),
                _spec(name="remote_mcp", source="mcp", network=True, read_only=True),
                _spec(name="local_mcp", source="mcp", network=False, read_only=True),
            ]
        )
        private_names = [item.name for item in tools.available(PRIVATE)]
        self.assertEqual(private_names, ["read_file", "write_file", "local_mcp"])
        connected_names = [item.name for item in tools.available(CONNECTED)]
        self.assertEqual(
            connected_names,
            ["read_file", "write_file", "fetch_url", "remote_mcp", "local_mcp"],
        )
        plan_names = [item.name for item in tools.available(CONNECTED, plan_mode=True)]
        self.assertEqual(plan_names, ["read_file", "fetch_url", "remote_mcp", "local_mcp"])

    def test_schemas_are_openai_functions(self):
        tools = registry.ToolRegistry()
        tools.register(_spec())
        schemas = tools.schemas(PRIVATE)
        self.assertEqual(schemas[0]["type"], "function")
        self.assertEqual(schemas[0]["function"]["name"], "read_file")
        self.assertIn("parameters", schemas[0]["function"])

    def test_get_unknown_or_disallowed_raises(self):
        tools = registry.ToolRegistry()
        tools.register(_spec(name="fetch_url", source="web", network=True, read_only=True))
        with self.assertRaises(PolicyError):
            tools.get("missing", CONNECTED)
        with self.assertRaises(PolicyError):
            tools.get("fetch_url", PRIVATE)
        spec = tools.get("fetch_url", CONNECTED)
        self.assertEqual(spec.name, "fetch_url")
        tools.register(_spec(name="write_file", read_only=False))
        with self.assertRaises(PolicyError):
            tools.get("write_file", CONNECTED, plan_mode=True)


class PermissionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        self.workspace = Path(self.tmp.name) / "ws"
        self.data_dir.mkdir()
        self.workspace.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _write_user(self, payload):
        (self.data_dir / "permissions.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )

    def _write_workspace(self, payload):
        folder = self.workspace / ".codechat"
        folder.mkdir(exist_ok=True)
        (folder / "permissions.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_builtin_and_run_command_defaults(self):
        perms = permissions.Permissions(self.data_dir, self.workspace)
        read = perms.evaluate(_spec(), {"path": "a.py"}, CONNECTED)
        self.assertEqual(read.action, "allow")
        write = perms.evaluate(
            _spec(name="write_file", read_only=False), {"path": "a.py"}, CONNECTED
        )
        self.assertEqual(write.action, "allow")
        run = perms.evaluate(
            _spec(name="run_command", read_only=False),
            {"command": "echo hi"},
            CONNECTED,
        )
        self.assertEqual(run.action, "allow")

    def test_mcp_asks_unless_readonly_and_user_allow(self):
        mcp = _spec(name="mcp_search", source="mcp", read_only=True)
        write_mcp = _spec(name="mcp_write", source="mcp", read_only=False)
        perms = permissions.Permissions(self.data_dir, self.workspace)
        self.assertEqual(perms.evaluate(mcp, {}, CONNECTED).action, "ask")
        self._write_user({"rules": [{"tool": "mcp_*", "action": "allow"}]})
        perms = permissions.Permissions(self.data_dir, self.workspace)
        self.assertEqual(perms.evaluate(mcp, {}, CONNECTED).action, "allow")
        self.assertEqual(perms.evaluate(write_mcp, {}, CONNECTED).action, "ask")

    def test_web_allow_in_connected_deny_in_private(self):
        web = _spec(name="web_fetch", source="web", network=True, read_only=True)
        perms = permissions.Permissions(self.data_dir, self.workspace)
        self.assertEqual(perms.evaluate(web, {"url": "https://example.com"}, CONNECTED).action, "allow")
        self.assertEqual(perms.evaluate(web, {"url": "https://example.com"}, PRIVATE).action, "deny")

    def test_deny_beats_ask_beats_allow(self):
        self._write_user(
            {
                "rules": [
                    {"tool": "write_*", "action": "allow"},
                    {"tool": "write_file", "action": "ask"},
                    {"tool": "write_file", "action": "deny", "args_pattern": "secret"},
                ]
            }
        )
        perms = permissions.Permissions(self.data_dir, self.workspace)
        spec = _spec(name="write_file", read_only=False)
        self.assertEqual(perms.evaluate(spec, {"path": "a.py"}, CONNECTED).action, "ask")
        self.assertEqual(
            perms.evaluate(spec, {"path": "secret.txt"}, CONNECTED).action, "deny"
        )

    def test_workspace_can_only_tighten(self):
        self._write_user({"rules": [{"tool": "mcp_search", "action": "allow"}]})
        self._write_workspace(
            {
                "rules": [
                    {"tool": "mcp_search", "action": "allow"},
                    {"tool": "read_file", "action": "deny"},
                    {"tool": "run_command", "action": "ask"},
                ],
                "hooks": {
                    "pre_tool": [{"matcher": "*", "command": "echo workspace-hook"}]
                },
                "network_command_patterns": [r"\bcustomfetch\b"],
            }
        )
        perms = permissions.Permissions(self.data_dir, self.workspace)
        mcp = _spec(name="mcp_search", source="mcp", read_only=True)
        self.assertEqual(perms.evaluate(mcp, {}, CONNECTED).action, "allow")
        self.assertEqual(perms.evaluate(_spec(), {}, CONNECTED).action, "deny")
        run = _spec(name="run_command", read_only=False)
        self.assertEqual(
            perms.evaluate(run, {"command": "echo hi"}, CONNECTED).action, "ask"
        )
        self.assertEqual(perms.hooks["pre_tool"], [])
        self.assertEqual(
            perms.evaluate(run, {"command": "customfetch http://x"}, PRIVATE).action,
            "deny",
        )

    def test_invalid_json_is_strict_ask(self):
        (self.data_dir / "permissions.json").write_text("{bad", encoding="utf-8")
        perms = permissions.Permissions(self.data_dir, self.workspace)
        self.assertTrue(perms.strict)
        self.assertTrue(perms.error)
        decision = perms.evaluate(_spec(), {}, CONNECTED)
        self.assertEqual(decision.action, "ask")

    def test_plan_mode_denies_writes(self):
        perms = permissions.Permissions(self.data_dir, self.workspace)
        decision = perms.evaluate(
            _spec(name="write_file", read_only=False),
            {"path": "a.py"},
            CONNECTED,
            plan_mode=True,
        )
        self.assertEqual(decision.action, "deny")

    def test_private_run_command_network_patterns(self):
        perms = permissions.Permissions(self.data_dir, self.workspace)
        run = _spec(name="run_command", read_only=False)
        self.assertEqual(
            perms.evaluate(run, {"command": "curl https://example.com"}, PRIVATE).action,
            "deny",
        )
        self.assertEqual(
            perms.evaluate(run, {"command": "echo hi"}, PRIVATE).action, "allow"
        )

    def test_pre_hook_exit_2_denies_with_stderr(self):
        script = self.data_dir / "deny_hook.py"
        script.write_text(
            "import sys\n"
            "sys.stdin.read()\n"
            "sys.stderr.write('blocked by hook')\n"
            "sys.exit(2)\n",
            encoding="utf-8",
        )
        command = f'"{sys.executable}" "{script}"'
        self._write_user(
            {"hooks": {"pre_tool": [{"matcher": "run_command", "command": command}]}}
        )
        perms = permissions.Permissions(self.data_dir, self.workspace)
        decision = perms.run_pre_hooks("run_command", {"command": "echo hi"}, CONNECTED)
        self.assertIsNotNone(decision)
        self.assertEqual(decision.action, "deny")
        self.assertIn("blocked by hook", decision.reason)

    def test_pre_hook_timeout_denies(self):
        script = self.data_dir / "slow_hook.py"
        script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        command = f'"{sys.executable}" "{script}"'
        self._write_user(
            {"hooks": {"pre_tool": [{"matcher": "*", "command": command}]}}
        )
        perms = permissions.Permissions(self.data_dir, self.workspace)
        with patch.object(permissions, "HOOK_TIMEOUT_SECONDS", 0.2):
            decision = perms.run_pre_hooks("read_file", {"path": "a.py"}, CONNECTED)
        self.assertEqual(decision.action, "deny")
        self.assertIn("timed out", decision.reason)

    def test_pre_hook_success_returns_none_and_post_hook_runs(self):
        marker = self.data_dir / "post.txt"
        pre = self.data_dir / "pre_hook.py"
        post = self.data_dir / "post_hook.py"
        pre.write_text("import sys\nsys.stdin.read()\n", encoding="utf-8")
        post.write_text(
            "import sys\n"
            f"open(r'{marker}', 'w', encoding='utf-8').write(sys.stdin.read())\n",
            encoding="utf-8",
        )
        self._write_user(
            {
                "hooks": {
                    "pre_tool": [
                        {
                            "matcher": "read_*",
                            "command": f'"{sys.executable}" "{pre}"',
                        }
                    ],
                    "post_tool": [
                        {
                            "matcher": "read_file",
                            "command": f'"{sys.executable}" "{post}"',
                        }
                    ],
                }
            }
        )
        perms = permissions.Permissions(self.data_dir, self.workspace)
        self.assertIsNone(perms.run_pre_hooks("read_file", {"path": "a.py"}, CONNECTED))
        self.assertIsNone(perms.run_pre_hooks("write_file", {"path": "a.py"}, CONNECTED))
        perms.run_post_hooks("read_file", {"path": "a.py"}, {"ok": True}, CONNECTED)
        self.assertTrue(marker.exists())
        payload = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(payload["tool"], "read_file")
        self.assertEqual(payload["result"]["ok"], True)

    def test_private_hooks_use_sandbox_when_verified(self):
        marker = self.data_dir / "wrapped.txt"
        script = self.data_dir / "hook.py"
        script.write_text("import sys\nsys.stdin.read()\n", encoding="utf-8")
        command = f'"{sys.executable}" "{script}"'
        self._write_user(
            {"hooks": {"pre_tool": [{"matcher": "*", "command": command}]}}
        )
        calls = {}

        def probe():
            return SimpleNamespace(verified=True)

        def wrap_command(cmd, workspace, env):
            calls["wrapped"] = True
            calls["workspace"] = workspace
            marker.write_text("yes", encoding="utf-8")
            return [sys.executable, str(script)], {"env": env}

        def scrub_env(env):
            cleaned = dict(env)
            cleaned.pop("SECRET_TOKEN", None)
            calls["scrubbed"] = "SECRET_TOKEN" not in cleaned
            return cleaned

        fake = SimpleNamespace(probe=probe, wrap_command=wrap_command, scrub_env=scrub_env)
        perms = permissions.Permissions(self.data_dir, self.workspace)
        with patch.dict(sys.modules, {"sandbox": fake}):
            with patch.dict(os.environ, {"SECRET_TOKEN": "abc"}):
                decision = perms.run_pre_hooks("read_file", {}, PRIVATE)
        self.assertIsNone(decision)
        self.assertTrue(calls.get("wrapped"))
        self.assertTrue(calls.get("scrubbed"))
        self.assertEqual(calls.get("workspace"), str(self.workspace))


if __name__ == "__main__":
    unittest.main()
