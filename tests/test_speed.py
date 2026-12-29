"""Speed-path contracts: packed tokenize, media charges, digest snippets, tree cache."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from context_budget import fit_context, reserved_output_tokens
from harness_guard import last_work_digest
from tokens import (
    IMAGE_MAX_TOKENS,
    IMAGE_MIN_TOKENS,
    cheap_tokens,
    count_packed,
    estimate_tokens,
    media_tokens,
    message_blob,
    message_text,
)
from tools import ToolRuntime


class TokenSpeedTests(unittest.TestCase):
    def test_tool_call_blob_counts_arguments_once(self):
        message = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": "{\"path\":\"a.py\"}"}}],
        }
        blob = message_blob(message)
        self.assertEqual(blob.count("write_file"), 1)
        self.assertEqual(message_text(message).count("write_file"), 1)

    def test_cheap_tokens_never_undercount_the_utf8_estimate(self):
        sample = '{"path":"app.py","content":"' + ("x" * 400) + '"}'
        self.assertGreaterEqual(cheap_tokens(sample), estimate_tokens(sample))

    def test_packed_count_uses_one_tokenize_call(self):
        calls = []

        def fake_count(text, base_url, timeout=8.0, policy=None):
            calls.append(text)
            return max(1, len(text) // 4), "server"

        with patch("tokens.count_tokens", side_effect=fake_count):
            count, source = count_packed(["alpha", "beta", "gamma"], "http://127.0.0.1:9/v1")
        self.assertEqual(source, "server")
        self.assertEqual(len(calls), 1)
        self.assertGreaterEqual(count, 3)

    def test_fit_context_packs_tokenize_instead_of_per_message(self):
        calls = []

        def fake_measure(messages, base_url):
            calls.append(len(messages))
            return 40, "server"

        history = [{"role": "user", "content": f"turn {n}"} for n in range(20)]
        with patch("context_budget.measure_messages", side_effect=fake_measure):
            fitted = fit_context(
                "system",
                history,
                {"role": "user", "content": "latest"},
                context_window=4096,
                max_tokens=512,
                base_url="http://127.0.0.1:9/v1",
            )
        self.assertLessEqual(len(calls), 3)
        self.assertEqual(fitted["messages"][-1]["content"], "latest")

    def test_output_reserve_does_not_lock_half_the_window(self):
        reserved = reserved_output_tokens(8192, 32768)
        self.assertLess(reserved, 32768 // 2)
        self.assertGreaterEqual(reserved, 768)

    def test_media_charges_use_size_when_known(self):
        unknown = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}}]}
        tiny = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}, "width": 1, "height": 1}]}
        large = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}, "width": 1280, "height": 1280}]}
        video = {
            "role": "user",
            "content": [{"type": "video_url", "video_url": {"url": "data:,"}, "frames": 4, "width": 768, "height": 768}],
        }
        self.assertEqual(media_tokens(unknown), IMAGE_MAX_TOKENS)
        self.assertEqual(media_tokens(tiny), IMAGE_MIN_TOKENS)
        self.assertEqual(media_tokens(large), IMAGE_MAX_TOKENS)
        self.assertEqual(media_tokens(video), 4 * IMAGE_MIN_TOKENS)


class HarnessSpeedTests(unittest.TestCase):
    def test_last_work_digest_keeps_short_read_snippets(self):
        digest = last_work_digest([{
            "role": "assistant",
            "content": "done",
            "metadata": {
                "tool_trace": [{
                    "name": "read_file",
                    "arguments": {"path": "app.py"},
                    "result": {"ok": True, "path": "app.py", "content": "print('hello from app')\n" + ("x" * 400)},
                }]
            },
        }])
        self.assertIn("read_file", digest)
        self.assertIn("hello from app", digest)
        self.assertLessEqual(len(digest), 2000)
        self.assertNotIn("read_file again if you need contents", digest)

    def test_read_file_honors_line_slice(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.txt"
            path.write_text("\n".join(f"line {n}" for n in range(1, 21)), encoding="utf-8")
            runtime = ToolRuntime(tmp, {}, lambda *args: {}, 5, lambda command: True)
            result = runtime.execute("read_file", {"path": "notes.txt", "start_line": 3, "end_line": 5})
        self.assertTrue(result["ok"])
        self.assertEqual(result["content"], "line 3\nline 4\nline 5")
        self.assertEqual(result["total_lines"], 20)

    def test_search_skips_ignored_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "keep.py").write_text("needle here\n", encoding="utf-8")
            hidden = root / "node_modules"
            hidden.mkdir()
            (hidden / "skip.py").write_text("needle hidden\n", encoding="utf-8")
            runtime = ToolRuntime(tmp, {}, lambda *args: {}, 5, lambda command: True)
            result = runtime.execute("search", {"query": "needle"})
        paths = [item["path"] for item in result["matches"]]
        self.assertTrue(any(path.endswith("keep.py") for path in paths))
        self.assertFalse(any("node_modules" in path for path in paths))

    def test_read_file_keeps_total_lines_when_slice_truncates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "long.txt"
            path.write_text("\n".join("x" * 80 for _ in range(400)), encoding="utf-8")
            runtime = ToolRuntime(tmp, {}, lambda *args: {}, 5, lambda command: True)
            result = runtime.execute("read_file", {"path": "long.txt"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["total_lines"], 400)

    def test_history_summary_keeps_nested_instructions(self):
        from context_budget import apply_history_summary

        system = "rules\n\nNESTED INSTRUCTIONS:\nkeep nested\n\nCACHED RUN MEMORY:\nkeep memory"
        updated = apply_history_summary(system, "old turns")
        self.assertIn("Earlier conversation summary:", updated)
        self.assertIn("keep nested", updated)
        self.assertIn("keep memory", updated)

    def test_file_tree_cache_reuses_text_until_revision_changes(self):
        from app import _TREE_CACHE, cached_directory_tree

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.py").write_text("x", encoding="utf-8")
            _TREE_CACHE.clear()
            first = cached_directory_tree(tmp)
            second = cached_directory_tree(tmp)
        self.assertEqual(first, second)
        self.assertIn("a.py", first)


if __name__ == "__main__":
    unittest.main()
