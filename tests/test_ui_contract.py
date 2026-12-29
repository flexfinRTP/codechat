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
        self.assertNotIn('id="toggle-thinking"', html)
        self.assertNotIn('id="toggle-review-sidebar"', html)
        self.assertIn('id="open-privacy"', html)
        self.assertIn('id="settings-modal"', html)
        settings_html = html.split('id="settings-modal"', 1)[1].split('id="concurrent-run-modal"', 1)[0]
        self.assertIn('id="open-privacy"', settings_html)
        header_html = html.split('class="header-actions"', 1)[1].split('</div>', 1)[0]
        self.assertNotIn('id="open-privacy"', header_html)
        self.assertNotIn('id="toggle-thinking"', header_html)
        self.assertNotIn('id="toggle-review-sidebar"', header_html)
        self.assertNotRegex(html, INLINE_HANDLER)
        self.assertNotIn("youtube-nocookie", html)
        self.assertNotIn("player.vimeo", html)
        self.assertRegex(html, r'id="private-mode-toggle"[^>]*checked')
        for modal_id in (
            "connected-confirm-modal",
            "remote-confirm-modal",
            "workspace-warning-modal",
            "mcp-approve-modal",
            "privacy-modal",
        ):
            self.assertRegex(
                html,
                rf'id="{modal_id}"[^>]*\bhidden\b',
                f"{modal_id} must start hidden",
            )
            self.assertRegex(
                html,
                rf'id="{modal_id}"[^>]*style="display:none;"',
                f"{modal_id} must start display:none",
            )

    def test_startup_hides_modals_and_keeps_private_default(self):
        css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\[hidden\]\s*\{\s*display:\s*none\s*!important;\s*\}")
        privacy = (ROOT / "static" / "privacy.js").read_text(encoding="utf-8")
        script = (ROOT / "static" / "script.js").read_text(encoding="utf-8")
        self.assertIn("hideStartupModals", privacy)
        self.assertIn("currentMode = 'private'", privacy)
        self.assertNotIn("confirmWorkspace(data.workspace_warning)", privacy)
        self.assertIn("showWelcomeScreen()", script)
        self.assertIn("modal.hidden = true", script)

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
                if not any(token in literal for token in ("/mcp/", "/privacy/", "/skills", "/local-models", "/conversation-mode", "/confirm-workspace", "/pick-folder", "/pick-files")):
                    continue
                js_path = _normalize_js_path(literal)
                if not any(_rule_matches(rule, js_path) for rule, _methods, _args in rules):
                    missing.append(f"{path.name}: unmatched literal {literal}")
        self.assertEqual(missing, [])

    def test_sidebar_groups_chats_by_workspace(self):
        html = self.client.get("/").get_data(as_text=True)
        script = (ROOT / "static" / "script.js").read_text(encoding="utf-8")
        harness = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
        self.assertIn('id="new-workspace-btn"', html)
        self.assertIn('title="Open Folder"', html)
        self.assertNotIn('id="new-conversation-btn"', html)
        self.assertIn("function groupConversationList(", script)
        self.assertIn("repo-new-chat", script)
        self.assertIn("repo-remove", script)
        self.assertIn("function openFolder(", script)
        self.assertIn("addSidebarWorkspace", script)
        self.assertIn("/workspace-recents", script)
        self.assertIn("insertConversationListItem", script)
        self.assertIn("insertConversationListItem", harness)
        self.assertNotIn("conversationList.insertBefore(createConversationListItem", harness)
        self.assertNotIn("setWorkspace(data.path);", script)
        self.assertIn("showUnsavedChat", script)
        css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn("REPO_FOLDER_COLORS", script)
        self.assertIn("--repo-folder-light", script)
        self.assertIn("--repo-folder-dark", script)
        self.assertIn(".sidebar.collapsed { width: 42px; min-width: 42px;", css)
        self.assertIn(".sidebar.collapsed .repo-chats", css)
        self.assertIn("--repo-folder-light", css)
        self.assertIn("--repo-folder-dark", css)

    def test_harness_prefill_hud_and_hides_seeded_user_plan(self):
        harness = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
        status_fn = re.search(
            r"function applyStatusEvent\([\s\S]*?\n    function ",
            harness,
        )
        self.assertIsNotNone(status_fn, "applyStatusEvent must exist")
        status_src = status_fn.group(0)
        self.assertIn("event.phase === 'prefill'", status_src)
        self.assertIn("Reading prompt", status_src)
        self.assertIn("if (!started)", status_src)
        self.assertIn("prompt_processed", harness)
        self.assertIn("prompt_tokens", harness)
        self.assertIn("prompt_tps", harness)
        self.assertIn("processing-meter-fill", harness)
        self.assertIn("keepThinkingLive(hud, run)", status_src)
        self.assertRegex(
            status_src,
            r"if \(hud\.thinkingLive \|\| \(run && run\.thinking\)\) \{\s*keepThinkingLive\(hud, run\);",
        )
        waiting_prefill = re.search(
            r"if \(event\.phase === 'waiting' && !started[\s\S]*?keepThinkingLive\(hud, run\);",
            status_src,
        )
        self.assertIsNotNone(waiting_prefill, "stale waiting must be treated as prefill")
        self.assertNotIn(
            "thinkingLive = ''",
            waiting_prefill.group(0),
            "waiting/prefill must not clear thinkingLive when thinking is already present",
        )
        self.assertIn("function isVisibleSessionPlan(", harness)
        self.assertIn("planTitleMatchesUser", harness)
        self.assertIn("isGreetingPlanTitle", harness)
        visible_fn = re.search(
            r"function isVisibleSessionPlan\([\s\S]*?\n    function ",
            harness,
        )
        self.assertIsNotNone(visible_fn)
        visible_src = visible_fn.group(0)
        self.assertIn("items.length > 1", visible_src)
        self.assertIn("planTitleMatchesUser(title, userText)) return false", visible_src)
        self.assertIn("isGreetingPlanTitle(title)) return false", visible_src)
        self.assertRegex(harness, r"Reading prompt \(\$\{quietSecs\}s\)")
        self.assertIn("!runHud.liveDetail && !isPrefillHud(runHud)", harness)

    def test_run_hud_keeps_status_inline(self):
        html = self.client.get("/").get_data(as_text=True)
        css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
        harness = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
        for field_id in (
            "processing-phase",
            "processing-status",
            "processing-thinking",
            "processing-elapsed",
            "processing-step",
            "processing-out",
            "processing-speed",
            "processing-context",
            "processing-tool",
            "overlay-stop-btn",
        ):
            self.assertIn(f'id="{field_id}"', html)
        self.assertIn(".run-hud-copy {", css)
        self.assertRegex(css, r"\.run-hud-copy \{[^}]*display:\s*flex;")
        self.assertIn("processing-phase').title", harness)
        self.assertIn("processing-status').title", harness)
        self.assertIn("thinkingEl.title", harness)

    def test_session_plan_can_collapse(self):
        html = self.client.get("/").get_data(as_text=True)
        harness = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
        css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn('id="session-plan-toggle"', html)
        self.assertIn('id="session-plan-header"', html)
        self.assertIn("function setSessionPlanCollapsed(", harness)
        self.assertIn("sessionPlanCollapsed", harness)
        self.assertIn("session-plan-header", harness)
        self.assertIn(".session-plan.collapsed .session-plan-list", css)

    def test_empty_assistant_chat_copies_banner_status(self):
        harness = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
        css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn("function syncAssistantWaitStatus(", harness)
        self.assertIn("function assistantReplyHasContent(", harness)
        self.assertIn("syncAssistantWaitStatus(viewedRun())", harness)
        self.assertIn("syncAssistantWaitStatus(run)", harness)
        self.assertIn("clearAssistantWaitStatus(run)", harness)
        self.assertIn("assistant-wait-status", harness)
        self.assertIn("assistant-wait-phase", css)
        self.assertIn("assistant-wait-detail", css)
        thinking_handler = re.search(
            r"if \(event\.type === 'thinking'\) \{[\s\S]*?if \(event\.type === 'tool_start'\)",
            harness,
        )
        self.assertIsNotNone(thinking_handler)
        self.assertIn("renderRunHud()", thinking_handler.group(0))
        token_handler = re.search(
            r"if \(event\.type === 'token'\) \{[\s\S]*?if \(event\.type === 'thinking'\)",
            harness,
        )
        self.assertIsNotNone(token_handler)
        self.assertIn("updateStreamingContent(", token_handler.group(0))
        restore = re.search(
            r"function restoreRunView\(run\) \{[\s\S]*?function onConversationShown",
            harness,
        )
        self.assertIsNotNone(restore)
        self.assertIn("paintStreamingPlainText(run.assistantEl)", restore.group(0))
        self.assertNotIn("renderFinishedAssistant(run.assistantEl, run.raw", restore.group(0))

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
