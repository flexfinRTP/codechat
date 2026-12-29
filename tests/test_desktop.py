"""Native window launch, backend selection, and single-instance lock."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import desktop
from paths import data_root

ROOT = Path(__file__).resolve().parents[1]


class DesktopBackendTests(unittest.TestCase):
    def test_windows_uses_edgechromium(self):
        self.assertEqual(desktop.backend_candidates("win32"), ["edgechromium"])
        self.assertEqual(desktop.window_backend("win32"), "edgechromium")

    def test_macos_uses_cocoa(self):
        self.assertEqual(desktop.backend_candidates("darwin"), ["cocoa"])

    def test_linux_prefers_gtk_off_kde(self):
        with patch.dict(os.environ, {"KDE_FULL_SESSION": "", "XDG_CURRENT_DESKTOP": "GNOME"}, clear=False), patch.object(
            desktop, "frozen", return_value=False
        ):
            os.environ.pop("PYWEBVIEW_GUI", None)
            os.environ.pop("CODECHAT_WINDOW_GUI", None)
            self.assertEqual(desktop.backend_candidates("linux"), ["gtk", "qt"])

    def test_linux_prefers_qt_on_kde(self):
        with patch.dict(os.environ, {"KDE_FULL_SESSION": "1", "XDG_CURRENT_DESKTOP": "KDE"}, clear=False), patch.object(
            desktop, "frozen", return_value=False
        ):
            os.environ.pop("PYWEBVIEW_GUI", None)
            os.environ.pop("CODECHAT_WINDOW_GUI", None)
            self.assertEqual(desktop.backend_candidates("linux"), ["qt", "gtk"])

    def test_frozen_linux_prefers_bundled_qt(self):
        with patch.object(desktop, "frozen", return_value=True):
            os.environ.pop("PYWEBVIEW_GUI", None)
            os.environ.pop("CODECHAT_WINDOW_GUI", None)
            self.assertEqual(desktop.backend_candidates("linux"), ["qt", "gtk"])

    def test_forced_gui_wins(self):
        with patch.dict(os.environ, {"CODECHAT_WINDOW_GUI": "qt"}, clear=False):
            self.assertEqual(desktop.backend_candidates("linux"), ["qt"])

    def test_resolve_uses_first_importable_backend(self):
        with patch.object(desktop, "backend_candidates", return_value=["gtk", "qt"]), patch.object(
            desktop, "backend_importable", side_effect=lambda name: name == "qt"
        ):
            self.assertEqual(desktop.resolve_window_backend("linux"), "qt")

    def test_resolve_raises_when_no_backend_loads(self):
        with patch.object(desktop, "backend_candidates", return_value=["gtk", "qt"]), patch.object(
            desktop, "backend_importable", return_value=False
        ):
            with self.assertRaises(RuntimeError) as raised:
                desktop.resolve_window_backend("linux")
        self.assertIn("Linux window toolkit", str(raised.exception))

    def test_window_icon_exists(self):
        icon = desktop.window_icon_path()
        self.assertIsNotNone(icon)
        self.assertTrue(Path(icon).is_file())
        self.assertTrue(str(icon).lower().endswith((".ico", ".png")))

    def test_windows_taskbar_identity_helpers_exist(self):
        source = (ROOT / "desktop.py").read_text(encoding="utf-8")
        app_source = (ROOT / "codechat_app.py").read_text(encoding="utf-8")
        self.assertIn("SetCurrentProcessExplicitAppUserModelID", source)
        self.assertIn("CodeChat.Desktop", source)
        self.assertIn("wm_seticon = 0x0080", source)
        self.assertIn("apply_app_identity()", app_source)
        self.assertIn("watch_windows_window_icon", app_source)
        self.assertIn("icon=icon", app_source)

    def test_browser_fallback_is_opt_in(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CODECHAT_ALLOW_BROWSER", None)
            self.assertFalse(desktop.browser_fallback_allowed())
        with patch.dict(os.environ, {"CODECHAT_ALLOW_BROWSER": "1"}, clear=False):
            self.assertTrue(desktop.browser_fallback_allowed())


class DesktopLockTests(unittest.TestCase):
    def tearDown(self):
        desktop.release_window_lock()

    def test_lock_is_exclusive_for_this_data_root(self):
        self.assertTrue(desktop.acquire_window_lock())
        desktop.release_window_lock()
        self.assertTrue(desktop.acquire_window_lock())

    def test_mutex_name_follows_data_root(self):
        name = desktop.mutex_name()
        self.assertTrue(name.startswith("Local\\CodeChat.Desktop.Window."))
        self.assertEqual(len(name.rsplit(".", 1)[-1]), 16)
        self.assertTrue(data_root().is_dir())

    def test_reuse_returns_false_for_the_owner(self):
        with patch.object(desktop, "focus_existing_window", return_value=True) as focus:
            self.assertFalse(desktop.reuse_running_window())
            focus.assert_not_called()


class DesktopLaunchContractTests(unittest.TestCase):
    def test_app_main_hands_off_to_the_desktop_window(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("codechat_app.py", source)
        self.assertIn("CODECHAT_SERVER_ONLY", source)
        self.assertIn("os.execv", source)

    def test_native_window_keeps_loopback_hosting(self):
        source = (ROOT / "codechat_app.py").read_text(encoding="utf-8")
        self.assertIn("require_loopback_bind", source)
        self.assertIn("prepare_runtime", source)
        self.assertIn("resolve_window_backend", source)
        self.assertIn("reuse_running_window", source)

    def test_linux_requirements_list_qt_packages(self):
        text = (ROOT / "requirements-linux.txt").read_text(encoding="utf-8")
        self.assertIn("PyQt6", text)
        self.assertIn("PyQt6-WebEngine", text)

    def test_windows_backend_loads_on_this_pc(self):
        if sys.platform != "win32":
            self.skipTest("Windows WebView2 backend check")
        self.assertTrue(desktop.backend_importable("edgechromium"))
        self.assertEqual(desktop.resolve_window_backend(), "edgechromium")


if __name__ == "__main__":
    unittest.main()
