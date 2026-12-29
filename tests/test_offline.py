import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "templates" / "index.html"
VENDOR = ROOT / "static" / "vendor"

REQUIRED_VENDOR = [
    "fontawesome/css/all.min.css",
    "fontawesome/webfonts/fa-solid-900.woff2",
    "fonts/fonts.css",
    "prism/prism.min.js",
    "prism/prism-tomorrow.min.css",
    "prism/components/prism-python.min.js",
    "marked/marked.min.js",
    "dompurify/purify.min.js",
    "mermaid/mermaid.min.js",
]


class OfflineAssetTests(unittest.TestCase):
    def test_index_has_no_cdn_assets(self):
        html = INDEX.read_text(encoding="utf-8")
        for token in ("cdnjs.cloudflare.com", "fonts.googleapis.com", "fonts.gstatic.com", "cdn.jsdelivr.net"):
            self.assertNotIn(token, html)
        self.assertIn("vendor/fontawesome/css/all.min.css", html)
        self.assertIn("vendor/fonts/fonts.css", html)
        mermaid_vendor = VENDOR / "mermaid" / "mermaid.min.js"
        self.assertTrue(mermaid_vendor.is_file())
        self.assertGreater(mermaid_vendor.stat().st_size, 0)
        self.assertNotIn("vendor/mermaid/mermaid.min.js", html)
        embed = (ROOT / "static" / "embed.js").read_text(encoding="utf-8")
        self.assertIn("/static/vendor/mermaid/mermaid.min.js", embed)

    def test_vendor_files_exist(self):
        for relative in REQUIRED_VENDOR:
            path = VENDOR / relative
            self.assertTrue(path.is_file(), relative)
            self.assertGreater(path.stat().st_size, 0, relative)

    def test_local_font_css_has_no_remote_urls(self):
        css = (VENDOR / "fonts" / "fonts.css").read_text(encoding="utf-8")
        fa = (VENDOR / "fontawesome" / "css" / "all.min.css").read_text(encoding="utf-8")
        self.assertNotIn("https://", css)
        self.assertIn("../webfonts/fa-solid-900.woff2", fa)

    def test_launcher_files_exist(self):
        for name in (
            "launcher.py",
            "start-codechat.bat",
            "start-codechat.ps1",
            "start-codechat.sh",
            "install-shortcut.ps1",
            "install-shortcut.sh",
            "build-exe.ps1",
            "build-exe.sh",
            "codechat_app.py",
            "desktop.py",
            "requirements-linux.txt",
            "CodeChat.spec",
            ".github/workflows/build-codechat.yml",
        ):
            self.assertTrue((ROOT / name).is_file(), name)

    def test_release_publishes_when_one_platform_fails(self):
        workflow = (ROOT / ".github" / "workflows" / "build-codechat.yml").read_text(encoding="utf-8")
        self.assertIn("always()", workflow)
        self.assertIn("needs.test.result == 'success'", workflow)
        self.assertIn("needs.windows.result == 'success' || needs.macos.result == 'success' || needs.linux.result == 'success'", workflow)
        self.assertIn("No platform packages were built", workflow)
        self.assertIn("Missing from this build:", workflow)
        self.assertIn('if [[ -f "$path" ]]', workflow)

    def test_launchers_open_the_native_window(self):
        launcher = (ROOT / "launcher.py").read_text(encoding="utf-8")
        desktop_app = (ROOT / "codechat_app.py").read_text(encoding="utf-8")
        desktop_helpers = (ROOT / "desktop.py").read_text(encoding="utf-8")
        self.assertNotIn("webbrowser.open", launcher)
        self.assertIn("codechat_app", launcher)
        self.assertIn("start_native_window", desktop_app)
        self.assertIn("browser_fallback_allowed", desktop_app)
        self.assertIn("CODECHAT_ALLOW_BROWSER", desktop_helpers)

    def test_brand_icon_files_exist(self):
        ico = ROOT / "static" / "codechat.ico"
        png = ROOT / "static" / "codechat-icon.png"
        self.assertTrue(ico.is_file())
        self.assertGreater(ico.stat().st_size, 0)
        self.assertTrue(png.is_file())
        html = INDEX.read_text(encoding="utf-8")
        self.assertIn("codechat.ico", html)
        self.assertIn("codechat-icon.png", html)
        shortcut = (ROOT / "install-shortcut.ps1").read_text(encoding="utf-8")
        self.assertIn("static\\codechat.ico", shortcut)
        spec = (ROOT / "CodeChat.spec").read_text(encoding="utf-8")
        self.assertIn("static/codechat.ico", spec)

    def test_runtime_reload_locks_chat(self):
        html = INDEX.read_text(encoding="utf-8")
        harness = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
        css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn('id="runtime-overlay"', html)
        self.assertIn("runtime-busy", css)
        self.assertIn("Wait for the model reload to finish", harness)
        self.assertIn("setRuntimeBusy(true, 'Reloading model')", harness)

    def test_run_hud_replaces_model_round_label(self):
        html = INDEX.read_text(encoding="utf-8")
        harness = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
        agent = (ROOT / "agent.py").read_text(encoding="utf-8")
        self.assertIn('id="processing-phase"', html)
        self.assertIn('id="processing-elapsed"', html)
        self.assertIn('id="processing-speed"', html)
        self.assertNotIn("Model round", agent)
        self.assertIn("applyStatusEvent", harness)
        self.assertIn("renderRunHud", harness)

    def test_enter_sends_chat_and_shift_enter_keeps_newline(self):
        script = (ROOT / "static" / "script.js").read_text(encoding="utf-8")
        self.assertIn("e.key !== 'Enter'", script)
        self.assertIn("e.shiftKey || e.altKey", script)
        self.assertIn("codeForm.requestSubmit()", script)


if __name__ == "__main__":
    unittest.main()
