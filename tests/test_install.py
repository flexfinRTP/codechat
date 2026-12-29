"""Installer, offline bundle, frozen profile, and desktop hardening tests."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build_offline_bundle
import codechat_app
import install
import policy
from paths import data_root


ROOT = Path(__file__).resolve().parents[1]


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name) / "dest"
        self.dest.mkdir()
        (self.dest / "requirements.txt").write_text("flask\n", encoding="utf-8")
        (self.dest / "requirements-connected.txt").write_text("mcp\n", encoding="utf-8")
        self.commands = []

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, command, cwd=None):
        self.commands.append(list(command))
        if command[1:3] == ["-m", "venv"]:
            venv_dir = Path(command[3])
            python = install.venv_python(venv_dir)
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("", encoding="utf-8")

    def test_local_only_writes_profile_and_skips_connected_requirements(self):
        result = install.run_install(
            dest=self.dest,
            source=self.dest,
            local_only=True,
            offline=False,
            wheelhouse=None,
            from_bundle=None,
            model=None,
            mmproj=None,
            model_id="ornith-uncensored",
            llama_dir=None,
            python=Path(sys.executable),
            interactive=False,
            runner=self.runner,
        )
        self.assertTrue(result["local_only"])
        profile = policy.load_install_profile(self.dest)
        self.assertTrue(profile.local_only)
        joined = [" ".join(cmd) for cmd in self.commands]
        self.assertTrue(any("requirements.txt" in item for item in joined))
        self.assertFalse(any("requirements-connected.txt" in item for item in joined))

    def test_connected_installs_connected_requirements(self):
        install.run_install(
            dest=self.dest,
            source=self.dest,
            local_only=False,
            offline=False,
            wheelhouse=None,
            from_bundle=None,
            model=None,
            mmproj=None,
            model_id="ornith-uncensored",
            llama_dir=None,
            python=Path(sys.executable),
            interactive=False,
            runner=self.runner,
        )
        self.assertFalse(policy.load_install_profile(self.dest).local_only)
        joined = [" ".join(cmd) for cmd in self.commands]
        self.assertTrue(any("requirements-connected.txt" in item for item in joined))

    def test_rerun_cannot_downgrade_local_only(self):
        policy.write_install_profile(True, self.dest)
        with self.assertRaises(install.InstallError):
            install.run_install(
                dest=self.dest,
                source=self.dest,
                local_only=False,
                offline=False,
                wheelhouse=None,
                from_bundle=None,
                model=None,
                mmproj=None,
                model_id="ornith-uncensored",
                llama_dir=None,
                python=Path(sys.executable),
                interactive=False,
                runner=self.runner,
                skip_venv=True,
            )
        self.assertTrue(policy.load_install_profile(self.dest).local_only)

    def test_offline_pip_uses_no_index(self):
        wheelhouse = Path(self.tmp.name) / "wheels"
        wheelhouse.mkdir()
        command = install.pip_install_command(
            Path("python"),
            self.dest / "requirements.txt",
            offline=True,
            wheelhouse=wheelhouse,
        )
        self.assertIn("--no-index", command)
        self.assertIn("--find-links", command)
        self.assertIn(str(wheelhouse), command)

    def test_interactive_prompt_defaults_to_private(self):
        chosen = install.resolve_local_only(
            None,
            self.dest,
            interactive=True,
            prompt=lambda _msg: "",
        )
        self.assertFalse(chosen)

    def test_interactive_prompt_can_select_local_only(self):
        chosen = install.resolve_local_only(
            None,
            self.dest,
            interactive=True,
            prompt=lambda _msg: "2",
        )
        self.assertTrue(chosen)

    def test_missing_choice_without_tty_defaults_to_private(self):
        chosen = install.resolve_local_only(None, self.dest, interactive=False)
        self.assertFalse(chosen)


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "requirements.txt").write_text("flask\n", encoding="utf-8")
        (self.source / "requirements-connected.txt").write_text("mcp\n", encoding="utf-8")
        (self.source / "install.py").write_text("# installer\n", encoding="utf-8")
        (self.source / "app.py").write_text("# app\n", encoding="utf-8")
        self.bundle = self.root / "bundle"
        self.model = self.root / "custom.gguf"
        self.mmproj = self.root / "custom-mmproj.gguf"
        self.model.write_bytes(b"gguf-model")
        self.mmproj.write_bytes(b"gguf-proj")
        self.llama = self.root / "llama-src"
        self.llama.mkdir()
        server = "llama-server.exe" if os.name == "nt" else "llama-server"
        (self.llama / server).write_bytes(b"server")

    def tearDown(self):
        self.tmp.cleanup()

    def test_bundle_manifest_hashes_and_optional_model_layout(self):
        build_offline_bundle.build_bundle(
            output=self.bundle,
            source=self.source,
            python=Path(sys.executable),
            local_only=True,
            model=self.model,
            mmproj=self.mmproj,
            model_id="ornith-uncensored",
            llama_dir=self.llama,
            skip_download=True,
        )
        payload = install.verify_manifest(self.bundle)
        self.assertTrue(payload["files"])
        placed = (
            self.bundle
            / "llm"
            / "models"
            / "ornith-1.5-9b-uncensored"
            / "Ornith-1.5-9B-Uncensored-Q4_K_M.gguf"
        )
        self.assertTrue(placed.is_file())
        self.assertEqual(placed.read_bytes(), b"gguf-model")
        server = "llama-server.exe" if os.name == "nt" else "llama-server"
        self.assertTrue((self.bundle / "llm" / "llama.cpp" / server).is_file())

    def test_tampered_bundle_fails_hash_check(self):
        build_offline_bundle.build_bundle(
            output=self.bundle,
            source=self.source,
            python=Path(sys.executable),
            local_only=True,
            skip_download=True,
        )
        target = self.bundle / "src" / "app.py"
        target.write_text("# tampered\n", encoding="utf-8")
        with self.assertRaises(install.InstallError):
            install.verify_manifest(self.bundle)

    def test_source_copy_omits_local_secret_and_cache_files(self):
        (self.source / "README.md").write_text("# CodeChat\n", encoding="utf-8")
        (self.source / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (self.source / "local.env").write_text("SECRET=2\n", encoding="utf-8")
        (self.source / "mcp.json").write_text("{}\n", encoding="utf-8")
        (self.source / "mcp_approvals.json").write_text("{}\n", encoding="utf-8")
        (self.source / "permissions.json").write_text("{}\n", encoding="utf-8")
        (self.source / "models.json").write_text("{}\n", encoding="utf-8")
        (self.source / "ffcacheABC").write_bytes(b"cache")
        (self.source / "build.err").write_text("err\n", encoding="utf-8")
        private = self.source / "webview-private"
        private.mkdir()
        (private / "Cookies").write_bytes(b"cookie")
        dest = self.root / "copied"
        install.copy_source_tree(self.source, dest)
        self.assertTrue((dest / "app.py").is_file())
        self.assertTrue((dest / "README.md").is_file())
        self.assertTrue((dest / "requirements.txt").is_file())
        for name in (
            ".env",
            "local.env",
            "mcp.json",
            "mcp_approvals.json",
            "permissions.json",
            "models.json",
            "ffcacheABC",
            "build.err",
            "webview-private",
        ):
            self.assertFalse((dest / name).exists(), name)

    def test_installer_copies_bundled_llm_into_dest(self):
        build_offline_bundle.build_bundle(
            output=self.bundle,
            source=self.source,
            python=Path(sys.executable),
            local_only=True,
            model=self.model,
            mmproj=self.mmproj,
            llama_dir=self.llama,
            skip_download=True,
        )
        dest = self.root / "installed"
        dest.mkdir()
        commands = []

        def runner(command, cwd=None):
            commands.append(list(command))
            if command[1:3] == ["-m", "venv"]:
                python = install.venv_python(Path(command[3]))
                python.parent.mkdir(parents=True, exist_ok=True)
                python.write_text("", encoding="utf-8")

        install.run_install(
            dest=dest,
            source=self.bundle / "src",
            local_only=True,
            offline=True,
            wheelhouse=self.bundle / "wheelhouse",
            from_bundle=self.bundle,
            model=None,
            mmproj=None,
            model_id="ornith-uncensored",
            llama_dir=None,
            python=Path(sys.executable),
            interactive=False,
            runner=runner,
        )
        model = (
            dest
            / "llm"
            / "models"
            / "ornith-1.5-9b-uncensored"
            / "Ornith-1.5-9B-Uncensored-Q4_K_M.gguf"
        )
        self.assertTrue(model.is_file())
        env_text = (dest / ".env").read_text(encoding="utf-8")
        self.assertIn("LLM_ROOT=", env_text)
        self.assertTrue(policy.load_install_profile(dest).local_only)
        self.assertTrue(any("--no-index" in cmd for cmd in commands))


class FrozenProfileTests(unittest.TestCase):
    def test_load_install_profile_uses_frozen_data_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "CodeChat.exe"
            exe.write_bytes(b"exe")
            with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "executable", str(exe)
            ), patch.object(sys, "platform", "win32"):
                root = data_root()
                self.assertEqual(root, Path(tmp))
                written = policy.write_install_profile(True, root)
                loaded = policy.load_install_profile(root)
                self.assertTrue(written.local_only)
                self.assertTrue(loaded.local_only)
                self.assertEqual(Path(loaded.path), root / "install.json")

    def test_local_only_flag_and_marker(self):
        self.assertTrue(codechat_app.local_only_requested(["--local-only"]))
        self.assertFalse(codechat_app.local_only_requested([]))


class DesktopHardeningTests(unittest.TestCase):
    def test_webview2_args_include_verified_chromium_flags(self):
        args = codechat_app.WEBVIEW2_PRIVACY_ARGS
        for flag in (
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-domain-reliability",
            "--disable-sync",
            "--metrics-recording-only",
            "--no-pings",
            "msSmartScreenProtection",
        ):
            self.assertIn(flag, args)

    def test_apply_webview2_args_sets_environment_on_windows(self):
        if sys.platform != "win32":
            self.skipTest("WebView2 args apply on Windows")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)
            merged = codechat_app.apply_webview2_browser_args()
            self.assertIn("--disable-background-networking", merged)
            self.assertEqual(
                os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"],
                merged,
            )

    def test_spec_lists_private_mode_modules_and_data(self):
        spec = (ROOT / "CodeChat.spec").read_text(encoding="utf-8")
        for name in (
            "policy",
            "mcp_client",
            "web_tools",
            "mcp_presets.json",
            "static/token.js",
            "trafilatura",
            "mcp",
            "desktop",
            "codechat_app",
            "picker",
            "slot_status",
        ):
            self.assertIn(name, spec)


if __name__ == "__main__":
    unittest.main()
