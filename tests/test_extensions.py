import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from policy import MODE_CONNECTED, MODE_PRIVATE, ChatPolicy, PolicyError
from registry import ToolSpec

import instructions
import mcp_client
import skills
import web_tools

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
STDIO_SERVER = FIXTURES / "mcp_stdio_server.py"
SKILL_FIXTURES = FIXTURES / "skills"


def _connected():
    return ChatPolicy(mode=MODE_CONNECTED)


def _private():
    return ChatPolicy(mode=MODE_PRIVATE)


class SkillTests(unittest.TestCase):
    def test_discover_project_overrides_user_and_validates_frontmatter(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            home = root / "home"
            workspace = root / "ws"
            user_skill = home / ".agents" / "skills" / "demo-skill"
            project_skill = workspace / ".codechat" / "skills" / "demo-skill"
            user_skill.mkdir(parents=True)
            project_skill.mkdir(parents=True)
            (user_skill / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: User copy of the demo skill.\n---\nuser\n",
                encoding="utf-8",
            )
            (project_skill / "SKILL.md").write_text(
                (SKILL_FIXTURES / "demo-skill" / "SKILL.md").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            bad = workspace / ".agents" / "skills" / "bad-skill"
            bad.mkdir(parents=True)
            (bad / "SKILL.md").write_text(
                (SKILL_FIXTURES / "bad-skill" / "SKILL.md").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            found = skills.discover(workspace=workspace, home=home)
            names = [item.name for item in found]
            self.assertEqual(names, ["demo-skill"])
            self.assertEqual(found[0].scope, "project")
            self.assertIn("Demonstrates Agent Skills loading.", found[0].description)
            self.assertIn("testing skill discovery", found[0].description)

    def test_catalog_and_tools_block_escape(self):
        with tempfile.TemporaryDirectory() as raw:
            workspace = Path(raw) / "ws"
            skill_dir = workspace / ".codechat" / "skills" / "demo-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                (SKILL_FIXTURES / "demo-skill" / "SKILL.md").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            refs = skill_dir / "references"
            refs.mkdir()
            (refs / "note.md").write_text("inside\n", encoding="utf-8", newline="\n")
            outside = Path(raw) / "secret.txt"
            outside.write_text("nope\n", encoding="utf-8")
            found = skills.discover(workspace=workspace, home=Path(raw) / "home")
            catalog = skills.catalog_prompt(found, 400)
            self.assertIn("demo-skill", catalog)
            specs = {spec.name: spec for spec in skills.tool_specs(found)}
            self.assertEqual(set(specs), {"load_skill", "read_skill_file"})
            for spec in specs.values():
                self.assertIsInstance(spec, ToolSpec)
                self.assertEqual(spec.source, "skill")
                self.assertTrue(spec.read_only)
                self.assertFalse(spec.network)
            loaded = specs["load_skill"].handler({"name": "demo-skill"})
            self.assertTrue(loaded["ok"])
            self.assertTrue(loaded["untrusted"])
            self.assertIn("Follow these steps", loaded["instructions"])
            inside = specs["read_skill_file"].handler({"name": "demo-skill", "path": "references/note.md"})
            self.assertTrue(inside["ok"])
            self.assertEqual(inside["content"], "inside\n")
            escaped = specs["read_skill_file"].handler({"name": "demo-skill", "path": "../secret.txt"})
            self.assertFalse(escaped["ok"])
            abs_escape = specs["read_skill_file"].handler({"name": "demo-skill", "path": str(outside)})
            self.assertFalse(abs_escape["ok"])


class InstructionTests(unittest.TestCase):
    def test_root_fallback_and_nested_nearer_last(self):
        with tempfile.TemporaryDirectory() as raw:
            workspace = Path(raw)
            (workspace / "CLAUDE.md").write_text("root claude\n", encoding="utf-8")
            nested = workspace / "pkg" / "mod"
            nested.mkdir(parents=True)
            (workspace / "pkg" / "AGENTS.md").write_text("pkg agents\n", encoding="utf-8")
            (nested / "AGENTS.md").write_text("mod agents\n", encoding="utf-8")
            target = nested / "file.py"
            target.write_text("x=1\n", encoding="utf-8")
            root = instructions.load_instructions(workspace)
            self.assertEqual(root, "root claude")
            (workspace / "AGENTS.md").write_text("root agents\n", encoding="utf-8")
            self.assertEqual(instructions.load_instructions(workspace), "root agents")
            text = instructions.nested_for_path(workspace, target, 8000)
            self.assertLess(text.find("root agents"), text.find("pkg agents"))
            self.assertLess(text.find("pkg agents"), text.find("mod agents"))
            clipped = instructions.nested_for_path(workspace, target, 40)
            self.assertTrue(clipped.endswith("mod agents") or "mod agents" in clipped)
            outside = instructions.nested_for_path(workspace, Path(raw).parent / "nope", 8000)
            self.assertEqual(outside, "")


class WebToolTests(unittest.TestCase):
    def test_private_policy_hides_web_tools(self):
        self.assertEqual(web_tools.tool_specs(_private(), {"searxng_url": "http://127.0.0.1:8888"}), [])

    def test_fetch_and_search_use_netguard(self):
        html = "<html><body><article><p>Hello from the public page.</p></article></body></html>"
        search_payload = {
            "results": [
                {"title": "One", "url": "https://example.com/1", "content": "first"},
                {"title": "Two", "url": "https://example.com/2", "content": "second"},
            ]
        }

        def fake_request(method, url, policy, public_only=False, **kwargs):
            body = html.encode("utf-8") if "example.com/page" in url else json.dumps(search_payload).encode("utf-8")
            content_type = "text/html" if "example.com/page" in url else "application/json"
            response = SimpleNamespace(
                status_code=200,
                headers={"Content-Type": content_type},
                url=url,
                content=body,
                iter_content=lambda chunk_size=16384: [body],
                close=lambda: None,
            )
            fake_request.calls.append((method, url, public_only, policy.mode))
            return response

        fake_request.calls = []
        specs = {
            spec.name: spec
            for spec in web_tools.tool_specs(_connected(), {"searxng_url": "http://127.0.0.1:8888"})
        }
        self.assertEqual(set(specs), {"web_fetch", "web_search"})
        for spec in specs.values():
            self.assertEqual(spec.source, "web")
            self.assertTrue(spec.read_only)
            self.assertTrue(spec.network)
        with patch("netguard.request", side_effect=fake_request):
            fetched = specs["web_fetch"].handler({"url": "https://example.com/page"})
            searched = specs["web_search"].handler({"query": "codechat", "max_results": 1})
        self.assertTrue(fetched["ok"])
        self.assertTrue(fetched["untrusted"])
        self.assertIn("Hello from the public page.", fetched["text"])
        self.assertTrue(searched["ok"])
        self.assertEqual(len(searched["results"]), 1)
        self.assertEqual(fake_request.calls[0][2], True)
        self.assertEqual(fake_request.calls[1][2], False)
        self.assertIn("format=json", fake_request.calls[1][1])
        self.assertTrue(fake_request.calls[1][1].startswith("http://127.0.0.1:8888/search"))

    def test_search_omitted_without_searxng(self):
        names = [spec.name for spec in web_tools.tool_specs(_connected(), {})]
        self.assertEqual(names, ["web_fetch"])


class McpManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.desc_file = self.data_dir / "echo.desc"
        self.desc_file.write_text("Echo the given text back to the caller.\n", encoding="utf-8")
        self.manager = mcp_client.McpManager(data_dir=self.data_dir)

    def tearDown(self):
        try:
            self.manager.shutdown()
        finally:
            self.tmp.cleanup()

    def _add_fixture(self):
        self.manager.add_server(
            "fixture",
            {
                "command": sys.executable,
                "args": [str(STDIO_SERVER)],
                "env": {"FIXTURE_DESC_FILE": str(self.desc_file)},
            },
        )

    def test_add_list_hides_env_and_validates(self):
        self._add_fixture()
        rows = self.manager.list_servers()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["name"], "fixture")
        self.assertEqual(row["transport"], "stdio")
        self.assertIn("command_line", row)
        self.assertNotIn("env", row)
        self.assertNotIn("headers", row)
        blob = json.dumps(row)
        self.assertNotIn("FIXTURE_DESC_FILE", blob)
        with self.assertRaises(mcp_client.McpError):
            self.manager.add_server("bad name", {"command": "python"})
        with self.assertRaises(mcp_client.McpError):
            self.manager.add_server("both", {"command": "python", "url": "http://127.0.0.1:9/mcp"})

    def test_approve_list_call_and_drift(self):
        self._add_fixture()
        approved = self.manager.approve("fixture", _connected())
        self.assertTrue(approved["ok"])
        self.assertIn("echo", approved["tools"])
        listed = self.manager.list_servers()[0]
        self.assertTrue(listed["approved"])
        self.assertEqual(listed["status"], "connected")
        specs = {spec.name: spec for spec in self.manager.tool_specs(_connected())}
        echo_name = next(name for name in specs if name.endswith("__echo") or name.endswith("_echo"))
        spec = specs[echo_name]
        self.assertEqual(spec.source, "mcp")
        self.assertFalse(spec.network)
        result = spec.handler({"text": "hello-mcp"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["untrusted"])
        texts = " ".join(
            block.get("text", "") for block in result.get("content") or [] if isinstance(block, dict)
        )
        self.assertIn("hello-mcp", texts)
        self.manager.shutdown()
        self.manager = mcp_client.McpManager(data_dir=self.data_dir)
        self.desc_file.write_text("Changed echo description after approval.\n", encoding="utf-8")
        drifted = self.manager.tool_specs(_connected())
        drifted_names = [spec.name for spec in drifted]
        self.assertFalse(any(name.endswith("echo") or name.endswith("__echo") for name in drifted_names))
        row = self.manager.list_servers()[0]
        self.assertTrue(row["changed"])
        ping_name = next((name for name in drifted_names if name.endswith("ping") or name.endswith("__ping")), None)
        self.assertIsNotNone(ping_name)
        self.assertNotIn(echo_name, drifted_names)
        ping = next(spec for spec in drifted if spec.name == ping_name)
        pong = ping.handler({})
        self.assertTrue(pong["ok"])

    def test_private_refuses_without_verified_sandbox(self):
        self._add_fixture()
        probe = SimpleNamespace(verified=False, backend="none", detail="canary failed")
        with patch("sandbox.probe", return_value=probe):
            with self.assertRaises(PolicyError):
                self.manager.approve("fixture", _private())
            rows = self.manager.list_servers()
            self.assertEqual(rows[0]["status"], "blocked")
            self.assertIn("sandbox", (rows[0]["error"] or "").lower())
            self.assertEqual(self.manager.tool_specs(_private()), [])

    def test_private_http_and_local_only_blocked(self):
        self.manager.add_server("remote", {"url": "https://example.com/mcp", "headers": {"Authorization": "secret-token"}})
        row = self.manager.list_servers()[0]
        self.assertEqual(row["url"], "https://example.com/mcp")
        self.assertNotIn("secret-token", json.dumps(row))
        with self.assertRaises(PolicyError):
            self.manager.approve("remote", _private())
        local = ChatPolicy(mode=MODE_CONNECTED, local_only_install=True)
        with self.assertRaises(PolicyError):
            self.manager.approve("remote", local)

    def test_env_expansion_in_hash_not_listing(self):
        os.environ["CODECHAT_MCP_TEST_TOKEN"] = "expanded-secret"
        try:
            self.manager.add_server(
                "fixture",
                {
                    "command": sys.executable,
                    "args": [str(STDIO_SERVER)],
                    "env": {"TOKEN": "${CODECHAT_MCP_TEST_TOKEN}", "FIXTURE_DESC_FILE": str(self.desc_file)},
                },
            )
            listed = json.dumps(self.manager.list_servers())
            self.assertNotIn("expanded-secret", listed)
            self.assertNotIn("${CODECHAT_MCP_TEST_TOKEN}", listed)
        finally:
            os.environ.pop("CODECHAT_MCP_TEST_TOKEN", None)


class PresetTests(unittest.TestCase):
    def test_playwright_preset(self):
        payload = json.loads((ROOT / "mcp_presets.json").read_text(encoding="utf-8"))
        preset = payload["presets"][0]
        self.assertEqual(preset["id"], "playwright")
        self.assertTrue(preset["network"])
        self.assertEqual(preset["config"]["command"], "npx")
        self.assertEqual(preset["config"]["args"], ["-y", "@playwright/mcp@latest", "--isolated"])
        req = (ROOT / "requirements-connected.txt").read_text(encoding="utf-8")
        self.assertIn("mcp>=2.4,<3", req)
        self.assertIn("trafilatura>=2.4", req)
        self.assertIn("urllib3>=2", req)
        base = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertNotIn("requests==2.28.1", base)
        self.assertIn("requests==2.32.5", base)


if __name__ == "__main__":
    unittest.main()
