"""UI contract: CSP, no remote loads, no inline handlers, JS routes match Flask."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from app import app
from security import flask_test_client

ROOT = Path(__file__).resolve().parents[1]
APP_JS = [
    ROOT / "static" / "script.js",
    ROOT / "static" / "harness.js",
    ROOT / "static" / "embed.js",
    ROOT / "static" / "privacy.js",
    ROOT / "static" / "token.js",
]
TEMPLATE = ROOT / "templates" / "index.html"
REMOTE_URL = re.compile(r"https?://[^\s\"'`]+", re.I)
INLINE_HANDLER = re.compile(
    r"\son(?:click|load|error|submit|change|input|keydown|keyup|keypress|focus|blur|mouse\w+)\s*=",
    re.I,
)
FETCH_CALL = re.compile(
    r"""fetch\(\s*(?:`([^`]+)`|'([^']+)'|"([^"]+)")""",
    re.M,
)
ROUTE_LITERAL = re.compile(r"""['"`](/[A-Za-z0-9_./?<>=${}-]*)['"`]""")


def _flask_rules():
    rules = []
    for rule in app.url_map.iter_rules():
        methods = {m for m in rule.methods if m not in {"HEAD", "OPTIONS"}}
        rules.append((str(rule), methods, rule.arguments))
    return rules


def _normalize_js_path(raw: str) -> str:
    path = raw.split("?")[0]
    path = re.sub(r"\$\{[^}]+\}", "1", path)
    return path


def _rule_matches(rule: str, path: str) -> bool:
    pattern = re.sub(r"<[^>]+>", r"[^/]+", rule)
    pattern = "^" + pattern.rstrip("/") + "/?$"
    return re.match(pattern, path.rstrip("/") or "/") is not None


def _methods_near(source: str, index: int) -> set[str]:
    window = source[index:index + 240]
    if re.search(r"""method\s*:\s*['"]POST['"]""", window, re.I):
        return {"POST"}
    return {"GET"}


class UiContractTests(unittest.TestCase):
    def setUp(self):
        self.client = flask_test_client(app)

    def test_csp_header_is_strict(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        csp = response.headers.get("Content-Security-Policy", "")
        self.assertIn("default-src 'self'", csp)
        self.assertIn("script-src 'self'", csp)
        self.assertIn("img-src 'self' data: blob:", csp)
        self.assertIn("media-src 'self' data: blob:", csp)
        self.assertIn("connect-src 'self'", csp)
        self.assertIn("font-src 'self'", csp)
        self.assertIn("frame-src 'self' blob:", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("https:", csp)
        self.assertNotIn("youtube", csp)
        self.assertNotIn("vimeo", csp)
        self.assertNotIn("unsafe-eval", csp)

    def test_index_has_private_mode_controls(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Private mode", html)
        self.assertIn('id="private-mode-toggle"', html)
        self.assertIn('id="connected-confirm-modal"', html)
        self.assertIn('id="remote-confirm-modal"', html)
        self.assertIn("outside tools and networks", html)
        self.assertIn("CodeChat is not collecting", html)
        self.assertIn("privacy.js", html)
        self.assertNotRegex(html, INLINE_HANDLER)
        self.assertNotIn("youtube-nocookie", html)
        self.assertNotIn("player.vimeo", html)

    def test_app_sources_have_no_remote_urls_or_inline_handlers(self):
        files = APP_JS + [TEMPLATE, ROOT / "static" / "style.css"]
        for path in files:
            text = path.read_text(encoding="utf-8")
            remotes = [
                match.group(0)
                for match in REMOTE_URL.finditer(text)
                if "127.0.0.1" not in match.group(0) and "localhost" not in match.group(0)
            ]
            self.assertEqual(remotes, [], f"{path.name} remote URLs: {remotes}")
            if path.suffix in {".html", ".js"}:
                self.assertIsNone(
                    INLINE_HANDLER.search(text),
                    f"{path.name} has an inline handler",
                )

    def test_js_fetch_calls_match_flask_routes(self):
        rules = _flask_rules()
        missing = []
        for path in APP_JS:
            source = path.read_text(encoding="utf-8")
            for match in FETCH_CALL.finditer(source):
                raw = next(group for group in match.groups() if group)
                if not raw.startswith("/"):
                    continue
                js_path = _normalize_js_path(raw)
                methods = _methods_near(source, match.start())
                found = False
                for rule, rule_methods, _args in rules:
                    if _rule_matches(rule, js_path) and methods <= rule_methods:
                        found = True
                        break
                if not found:
                    missing.append(f"{path.name}: {sorted(methods)} {raw}")
            for literal in ROUTE_LITERAL.findall(source):
                if literal.startswith("/static"):
                    continue
                if not any(token in literal for token in ("/mcp/", "/privacy/", "/skills", "/local-models", "/conversation-mode", "/confirm-workspace")):
                    continue
                js_path = _normalize_js_path(literal)
                if not any(_rule_matches(rule, js_path) for rule, _methods, _args in rules):
                    missing.append(f"{path.name}: unmatched literal {literal}")
        self.assertEqual(missing, [])

    def test_pending_and_checkpoints_require_conversation_id_in_js(self):
        harness = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
        self.assertIn("/pending-changes?conversation_id=", harness)
        self.assertIn("/checkpoints?conversation_id=", harness)
        bare_pending = self.client.get("/pending-changes")
        bare_checks = self.client.get("/checkpoints")
        self.assertEqual(bare_pending.status_code, 400)
        self.assertEqual(bare_checks.status_code, 400)


if __name__ == "__main__":
    unittest.main()
