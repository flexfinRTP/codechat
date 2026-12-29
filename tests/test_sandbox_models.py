import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import local_models
import runtime_control
import sandbox
from sandbox import network_command_reason, probe, scrub_env, wrap_command


class ScrubEnvTests(unittest.TestCase):
    def test_removes_secrets_credentials_and_proxies(self):
        cleaned = scrub_env({
            "PATH": "/usr/bin",
            "SYSTEMROOT": r"C:\Windows",
            "OPENAI_API_KEY": "secret",
            "HF_TOKEN": "hf",
            "DB_PASSWORD": "pw",
            "AWS_SECRET_ACCESS_KEY": "aws",
            "HTTP_PROXY": "http://proxy",
            "https_proxy": "http://proxy",
            "SSH_AUTH_SOCK": "/tmp/agent",
            "TEMP": "/tmp",
        })
        self.assertEqual(cleaned["PATH"], "/usr/bin")
        self.assertEqual(cleaned["SYSTEMROOT"], r"C:\Windows")
        self.assertEqual(cleaned["TEMP"], "/tmp")
        for key in (
            "OPENAI_API_KEY",
            "HF_TOKEN",
            "DB_PASSWORD",
            "AWS_SECRET_ACCESS_KEY",
            "HTTP_PROXY",
            "https_proxy",
            "SSH_AUTH_SOCK",
        ):
            self.assertNotIn(key, cleaned)


class NetworkCommandTests(unittest.TestCase):
    def test_detects_common_network_tools(self):
        samples = [
            "curl https://example.com",
            r"C:\Windows\System32\curl.exe http://example.com/x",
            "wget http://example.com/file",
            "Invoke-WebRequest http://example.com",
            "iwr http://example.com",
            "Invoke-RestMethod http://example.com",
            "irm http://example.com",
            "Start-BitsTransfer -Source http://example.com/a -Destination a",
            "certutil -urlcache -split -f http://example.com/a a.bin",
            "ssh user@example.com",
            "scp file user@example.com:.",
            "sftp user@example.com",
            "ftp example.com",
            "nc example.com 80",
            "git push origin master",
            "git pull",
            "git fetch --all",
            "git clone https://example.com/repo.git",
            "git ls-remote origin",
            "pip install requests",
            "python -m pip install requests",
            "npm install",
            "yarn add left-pad",
            "pnpm install",
            "cargo install ripgrep",
            "go get example.com/mod",
            "apt-get install git",
            "brew install jq",
            "winget install Git.Git",
            "choco install git",
            "npx cowsay hi",
            "docker pull alpine",
            "docker push my/image",
            "echo hi && curl http://example.com",
            'powershell -NoProfile -Command "curl http://example.com"',
            'cmd /c "wget http://example.com"',
        ]
        for command in samples:
            self.assertIsNotNone(network_command_reason(command), command)

    def test_allows_local_and_unrelated_commands(self):
        samples = [
            "git status",
            "echo curling",
            "python test_curl.py",
            "echo http://127.0.0.1:8080/v1/models",
            "echo http://localhost:5000",
            "python -c \"print('http://localhost')\"",
            "pip show requests",
            "npm test",
            "git commit -m 'fetch later'",
        ]
        for command in samples:
            self.assertIsNone(network_command_reason(command), command)

    def test_extra_patterns_are_honored(self):
        self.assertIsNotNone(network_command_reason("custom-fetch now", extra_patterns=(r"custom-fetch",)))


class ProbeTests(unittest.TestCase):
    def test_probe_returns_status_and_windows_is_unverified(self):
        status = probe(force=True)
        self.assertIsInstance(status.verified, bool)
        self.assertTrue(status.detail)
        if os.name == "nt":
            self.assertFalse(status.verified)
            self.assertIsNone(status.backend)
            self.assertIn("not verified", status.detail.lower())
            with self.assertRaises(RuntimeError):
                wrap_command("echo hi", os.getcwd(), os.environ.copy())

    def test_cached_probe_is_stable_until_forced(self):
        first = probe(force=True)
        second = probe()
        self.assertEqual(first, second)


class LocalModelCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.gguf = self.root / "custom-model.gguf"
        self.gguf.write_bytes(b"gguf")
        self.proj = self.root / "custom-mmproj.gguf"
        self.proj.write_bytes(b"proj")
        self.patcher = patch("local_models.data_root", return_value=self.root)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_builtins_are_listed_and_not_removable(self):
        ids = [row["id"] for row in local_models.list_models()]
        self.assertIn("ornith-uncensored", ids)
        self.assertIn("unbound-v2", ids)
        ornith = local_models.get_model("ornith-uncensored")
        self.assertTrue(ornith["builtin"])
        self.assertEqual(ornith["label"], "Ornith")
        with self.assertRaises(ValueError):
            local_models.remove_model("ornith-uncensored")

    def test_add_list_get_and_remove_user_model(self):
        added = local_models.add_model(self.gguf, label="Custom", mmproj=self.proj)
        self.assertEqual(added["label"], "Custom")
        self.assertFalse(added["builtin"])
        self.assertTrue(added["available"])
        self.assertEqual(Path(added["path"]), self.gguf.resolve())
        listed = {row["id"]: row for row in local_models.list_models()}
        self.assertIn(added["id"], listed)
        fetched = local_models.get_model(added["id"])
        self.assertEqual(fetched["id"], added["id"])
        stored = json.loads((self.root / "models.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["models"][0]["id"], added["id"])
        self.assertEqual(runtime_control.normalize_model(added["id"]), added["id"])
        local_models.remove_model(added["id"])
        ids = [row["id"] for row in local_models.list_models()]
        self.assertNotIn(added["id"], ids)

    def test_rejects_missing_non_gguf_and_unc_paths(self):
        with self.assertRaises(ValueError):
            local_models.add_model(self.root / "missing.gguf")
        text = self.root / "notes.txt"
        text.write_text("nope", encoding="utf-8")
        with self.assertRaises(ValueError):
            local_models.add_model(text)
        with self.assertRaises(ValueError):
            local_models.add_model(r"\\fileserver\share\model.gguf")
        with self.assertRaises(ValueError):
            local_models.add_model("//fileserver/share/model.gguf")


class LocalServerVerifyTests(unittest.TestCase):
    def test_local_base_url_uses_loopback_config(self):
        self.assertEqual(runtime_control.local_base_url(), "http://127.0.0.1:8080/v1")
        args = runtime_control.launch_args(16384, "ornith-uncensored")
        self.assertIn("--host", args)
        self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
        self.assertIn("--offline", args)
        self.assertNotIn("-hf", args)
        self.assertNotIn("--model-url", args)
        t_index = args.index("-t")
        self.assertEqual(
            args[t_index:t_index + 14],
            ["-t", "16", "-tb", "16", "-b", "2048", "-ub", "512", "-np", "1", "--cache-reuse", "256", "--cache-ram", "8192"],
        )
        self.assertEqual(args[args.index("-ub") + 1], "512")
        self.assertIn("--jinja", args)
        self.assertEqual(args[args.index("-ngl") + 1], "99")
        self.assertEqual(args[args.index("-fa") + 1], "on")
        self.assertEqual(args[args.index("-ctk") + 1], "q8_0")
        self.assertEqual(args[args.index("-ctv") + 1], "q8_0")

    def test_verify_local_server_accepts_catalog_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / "catalog.gguf"
            model.write_bytes(b"gguf")
            response = Mock()
            response.ok = True
            response.status_code = 200
            response.json.return_value = {"model_path": str(model)}
            with patch("runtime_control.requests.Session.get", return_value=response) as getter:
                with patch("local_models.find_by_file", return_value={"id": "ornith-uncensored"}):
                    ok, message = runtime_control.verify_local_server()
            self.assertTrue(ok, message)
            self.assertIn("ornith-uncensored", message)
            getter.assert_called()

    def test_verify_local_server_fails_closed_for_unknown_or_missing(self):
        response = Mock()
        response.ok = True
        response.status_code = 200
        response.json.return_value = {"model_path": "missing-model.gguf"}
        with patch("runtime_control.requests.Session.get", return_value=response):
            ok, message = runtime_control.verify_local_server()
        self.assertFalse(ok)
        self.assertIn("not an existing local file", message)

        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / "foreign.gguf"
            model.write_bytes(b"gguf")
            response.json.return_value = {"model_path": str(model)}
            with patch("runtime_control.requests.Session.get", return_value=response):
                with patch("local_models.find_by_file", return_value=None):
                    ok, message = runtime_control.verify_local_server()
            self.assertFalse(ok)
            self.assertIn("not in the local model catalog", message)


if __name__ == "__main__":
    unittest.main()
