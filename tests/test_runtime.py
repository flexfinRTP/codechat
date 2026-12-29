import unittest

from paths import data_root, resolve_llm_root, resource_root
from runtime_control import (
    clamp_max_tokens,
    extract_n_ctx,
    is_reloading,
    launch_args,
    moe_for_context,
    normalize_context,
    normalize_model,
    runtime_status,
    sync_cline,
)


class PathTests(unittest.TestCase):
    def test_source_roots_point_at_the_repo(self):
        self.assertTrue((resource_root() / "templates" / "index.html").is_file())
        self.assertTrue((resource_root() / "app.py").is_file())
        self.assertTrue(data_root().is_dir())

    def test_llm_root_finds_an_existing_folder(self):
        root = resolve_llm_root()
        self.assertTrue(str(root))

    def test_desktop_entry_selects_a_window_backend(self):
        from codechat_app import window_backend
        self.assertIn(window_backend(), {"edgechromium", "cocoa", "gtk", "qt"})


class RuntimeControlTests(unittest.TestCase):
    def test_normalize_context_accepts_presets(self):
        self.assertEqual(normalize_context("32768"), 32768)
        self.assertEqual(moe_for_context(65536), 40)

    def test_normalize_context_rejects_other_sizes(self):
        with self.assertRaises(ValueError):
            normalize_context(12000)

    def test_extract_n_ctx_reads_props_shapes(self):
        self.assertEqual(extract_n_ctx({"n_ctx": 8192}), 8192)
        self.assertEqual(extract_n_ctx({"default_generation_settings": {"n_ctx": 16384}}), 16384)
        self.assertEqual(
            extract_n_ctx({"default_generation_settings": {"params": {"n_ctx": 4096}}}),
            4096,
        )

    def test_clamp_max_tokens_stays_inside_window(self):
        self.assertEqual(clamp_max_tokens(8192, 4096), 3584)
        self.assertEqual(clamp_max_tokens(1024, 16384), 1024)
        self.assertEqual(clamp_max_tokens(20000, 16384), 15872)

    def test_normalize_model_accepts_local_ids(self):
        self.assertEqual(normalize_model("ornith-uncensored"), "ornith-uncensored")
        self.assertEqual(normalize_model("unbound-v2"), "unbound-v2")

    def test_normalize_model_rejects_unknown_ids(self):
        with self.assertRaises(ValueError):
            normalize_model("muse-glimmer")

    def test_ornith_launch_uses_full_gpu_offload(self):
        args = launch_args(16384, "ornith-uncensored")
        self.assertIn("ornith-uncensored", args)
        self.assertIn("--reasoning", args)
        self.assertIn("--offline", args)
        self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
        self.assertNotIn("--n-cpu-moe", args)
        self._assert_speed_flags(args)
        if any(str(item).endswith("mmproj-Ornith-1.5-9B-BF16.gguf") for item in args):
            self.assertIn("--mmproj", args)
            self.assertIn("--no-mmproj-offload", args)
            self.assertIn("--image-min-tokens", args)

    def _assert_speed_flags(self, args):
        self.assertEqual(args[args.index("-ngl") + 1], "99")
        self.assertEqual(args[args.index("-fa") + 1], "on")
        self.assertEqual(args[args.index("-ctk") + 1], "q8_0")
        self.assertEqual(args[args.index("-ctv") + 1], "q8_0")
        t_index = args.index("-t")
        self.assertEqual(
            args[t_index:t_index + 14],
            ["-t", "16", "-tb", "16", "-b", "2048", "-ub", "512", "-np", "1", "--cache-reuse", "256", "--cache-ram", "8192"],
        )
        self.assertEqual(args[args.index("-ub") + 1], "512")
        self.assertIn("--jinja", args)
        self.assertIn("--reasoning", args)

    def test_qwen4_launch_keeps_moe_offload(self):
        args = launch_args(16384, "unbound-v2")
        self.assertIn("--n-cpu-moe", args)
        self.assertIn("unbound-v2", args)
        self.assertIn("--reasoning", args)
        self.assertIn("--reasoning-format", args)
        self._assert_speed_flags(args)

    def test_sync_cline_registers_both_local_models(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings"
            with patch("runtime_control.CLINE_SETTINGS_DIR", settings):
                sync_cline(32768, 8192, "unbound-v2")
            models = json.loads((settings / "models.json").read_text(encoding="utf-8"))
            providers = json.loads((settings / "providers.json").read_text(encoding="utf-8"))
        catalog = models["providers"]["openai-compatible"]["models"]
        self.assertIn("ornith-uncensored", catalog)
        self.assertIn("unbound-v2", catalog)
        self.assertEqual(providers["lastUsedProvider"], "openai-compatible")
        self.assertEqual(providers["providers"]["openai-compatible"]["settings"]["model"], "unbound-v2")
        self.assertEqual(
            providers["providers"]["openai-compatible"]["settings"]["baseUrl"],
            "http://127.0.0.1:8080/v1",
        )

    def test_detect_vision_and_video_share_one_props_within_ttl(self):
        from unittest.mock import Mock, patch

        from runtime_control import detect_video, detect_vision, invalidate_runtime_caches

        settings = {
            "vision_mode": "auto",
            "base_url": "http://127.0.0.1:8080/v1",
        }
        response = Mock()
        response.ok = True
        response.json.return_value = {
            "n_ctx": 16384,
            "modalities": {"vision": True, "video": True, "audio": False},
        }
        invalidate_runtime_caches()
        with patch("runtime_control._http_get", return_value=response) as getter:
            self.assertTrue(detect_vision(settings))
            self.assertTrue(detect_video(settings))
            self.assertEqual(getter.call_count, 1)
            props_url = getter.call_args[0][0]
            self.assertTrue(str(props_url).endswith("/props"))
        invalidate_runtime_caches()

    def test_runtime_status_reports_reload_flag(self):
        self.assertFalse(is_reloading())
        status = runtime_status("http://127.0.0.1:9/v1", 16384)
        self.assertIn("reloading", status)
        self.assertFalse(status["reloading"])

    def test_process_rejects_chat_during_reload(self):
        from unittest.mock import patch
        from app import app
        from security import flask_test_client

        client = flask_test_client(app)
        with patch("app.is_reloading", return_value=True):
            response = client.post("/process", data={"prompt": "hello"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("reload", response.get_json()["error"].lower())


if __name__ == "__main__":
    unittest.main()
