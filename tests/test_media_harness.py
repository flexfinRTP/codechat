import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import os

from attachments import (
    UPLOAD_DIR,
    bound_history_media,
    build_user_content,
    ensure_upload_dir,
    hydrate_attachment,
    media_record_from_path,
    media_ref_from_path,
    replay_history_media,
    strip_media_parts,
    tool_media_message,
)
from context_budget import compact_run_messages, drop_orphan_tools, estimate_messages, set_message_text
from media_prep import ffmpeg_bin, prepare_media_file
from runtime_control import advertised_inputs, detect_video, detect_vision, sync_cline
from tokens import IMAGE_MAX_TOKENS, media_tokens, message_text
from tools import TOOL_SCHEMAS, ToolRuntime, tool_schemas


PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _image_message(label: str) -> dict:
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": label},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,xx"}},
        ],
    }


class SchemaAndPromptTests(unittest.TestCase):
    def test_read_file_schema_claims_only_supported_modalities(self):
        vision = tool_schemas(True, False)[1]["function"]["description"]
        none = tool_schemas(False, False)[1]["function"]["description"]
        both = tool_schemas(True, True)[1]["function"]["description"]
        self.assertIn("image", vision)
        self.assertNotIn("video files: the tool result", vision)
        self.assertIn("does not receive pixels", none)
        self.assertIn("image and video", both)
        raw = TOOL_SCHEMAS[1]["function"]["description"]
        self.assertIn("does not receive pixels", raw)
        self.assertNotIn("pixels are sent", raw.lower())

    def test_read_file_result_matches_loaded_modalities(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "still.png"
            path.write_bytes(PNG_1X1)
            plain = ToolRuntime(tmp, {}, lambda *args: {}, 5, lambda command: True)
            vision = ToolRuntime(tmp, {}, lambda *args: {}, 5, lambda command: True, vision_enabled=True)
            denied = plain.tool_read_file({"path": str(path)})
            allowed = vision.tool_read_file({"path": str(path)})
        self.assertIn("does not receive image pixels", denied["content"])
        self.assertIn("Pixels are sent", allowed["content"])

    def test_system_prompt_matches_loaded_modalities(self):
        from app import build_agent_system_prompt

        vision = build_agent_system_prompt(vision_enabled=True, video_enabled=False)
        plain = build_agent_system_prompt(vision_enabled=False, video_enabled=False)
        self.assertIn("images", vision)
        self.assertIn("does not receive pixels", plain)


class CapabilityTests(unittest.TestCase):
    def test_vision_on_does_not_force_video(self):
        settings = {"vision_mode": "on", "base_url": "http://127.0.0.1:9/v1"}
        with patch("runtime_control.read_modalities", return_value={"vision": False, "video": False, "audio": False}):
            self.assertTrue(detect_vision(settings))
            self.assertFalse(detect_video(settings))

    def test_auto_video_follows_props(self):
        settings = {"vision_mode": "auto", "base_url": "http://127.0.0.1:9/v1"}
        with patch("runtime_control.read_modalities", return_value={"vision": True, "video": True, "audio": False}):
            self.assertTrue(detect_video(settings))

    def test_opencode_inputs_follow_loaded_model(self):
        spec = {"alias": "ornith-uncensored", "mmproj": Path("missing-mmproj.gguf")}
        live = {"vision": True, "video": False}
        self.assertEqual(advertised_inputs(spec, "ornith-uncensored", live), ["text", "image"])
        self.assertEqual(advertised_inputs(spec, "unbound-v2", live), ["text"])

    def test_unloaded_opencode_models_do_not_advertise_from_mmproj(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "mmproj.gguf"
            proj.write_bytes(b"gguf-proj")
            spec = {"alias": "ornith-uncensored", "mmproj": proj}
            live = {"vision": True, "video": True}
            self.assertEqual(advertised_inputs(spec, None, None), ["text"])
            self.assertEqual(advertised_inputs(spec, "unbound-v2", live), ["text"])
            self.assertEqual(advertised_inputs(spec, "ornith-uncensored", live), ["text", "image", "video"])

    def test_cline_models_follow_loaded_modalities(self):
        import json

        def _sync(loaded, live, selected):
            with tempfile.TemporaryDirectory() as tmp:
                settings = Path(tmp) / "settings"
                with patch("runtime_control.CLINE_SETTINGS_DIR", settings), patch(
                    "runtime_control.read_server_model", return_value=loaded
                ), patch("runtime_control.read_modalities", return_value=live):
                    sync_cline(32768, 8192, selected)
                models = json.loads((settings / "models.json").read_text(encoding="utf-8"))
                providers = json.loads((settings / "providers.json").read_text(encoding="utf-8"))
            return models, providers

        unloaded, unloaded_providers = _sync(None, None, "ornith-uncensored")
        catalog = unloaded["providers"]["openai-compatible"]["models"]
        for alias in ("ornith-uncensored", "unbound-v2"):
            self.assertFalse(catalog[alias]["supportsVision"])
            self.assertEqual(catalog[alias]["modalities"]["input"], ["text"])
            self.assertNotIn("images", catalog[alias]["capabilities"])
        self.assertNotIn("vision", unloaded["providers"]["openai-compatible"]["provider"]["capabilities"])
        self.assertNotIn(
            "vision",
            unloaded_providers["providers"]["openai-compatible"]["settings"]["capabilities"],
        )

        live = {"vision": True, "video": True, "audio": False}
        loaded, loaded_providers = _sync("ornith-uncensored", live, "ornith-uncensored")
        catalog = loaded["providers"]["openai-compatible"]["models"]
        self.assertTrue(catalog["ornith-uncensored"]["supportsVision"])
        self.assertEqual(catalog["ornith-uncensored"]["modalities"]["input"], ["text", "image", "video"])
        self.assertIn("images", catalog["ornith-uncensored"]["capabilities"])
        self.assertFalse(catalog["unbound-v2"]["supportsVision"])
        self.assertEqual(catalog["unbound-v2"]["modalities"]["input"], ["text"])
        self.assertIn("vision", loaded["providers"]["openai-compatible"]["provider"]["capabilities"])
        self.assertIn(
            "vision",
            loaded_providers["providers"]["openai-compatible"]["settings"]["capabilities"],
        )

        text_only, text_providers = _sync(
            "unbound-v2",
            {"vision": False, "video": False, "audio": False},
            "unbound-v2",
        )
        catalog = text_only["providers"]["openai-compatible"]["models"]
        self.assertFalse(catalog["unbound-v2"]["supportsVision"])
        self.assertEqual(catalog["unbound-v2"]["modalities"]["input"], ["text"])
        self.assertNotIn("vision", text_only["providers"]["openai-compatible"]["provider"]["capabilities"])
        self.assertNotIn(
            "vision",
            text_providers["providers"]["openai-compatible"]["settings"]["capabilities"],
        )


class BudgetAndCompactionTests(unittest.TestCase):
    def test_image_tokens_use_vision_cap(self):
        message = _image_message("look")
        self.assertEqual(media_tokens(message), IMAGE_MAX_TOKENS)
        self.assertGreater(estimate_messages([message]), IMAGE_MAX_TOKENS)
        self.assertEqual(message_text(message), "look")
        self.assertNotIn("[image]", message_text(message))
        self.assertLess(estimate_messages([message]), IMAGE_MAX_TOKENS + 32)

    def test_video_tokens_scale_with_frames(self):
        message = {
            "role": "user",
            "content": [
                {"type": "text", "text": "clip"},
                {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,xx"}, "frames": 4},
            ],
        }
        self.assertEqual(media_tokens(message), 4 * IMAGE_MAX_TOKENS)

    def test_truncation_keeps_media_parts(self):
        message = _image_message("a" * 4000)
        updated = set_message_text(message, "trimmed")
        types = [part.get("type") for part in updated["content"]]
        self.assertEqual(types, ["text", "image_url"])

    def test_compaction_evicts_old_media_with_a_note(self):
        messages = [
            {"role": "system", "content": "sys"},
            _image_message("old picture"),
            {"role": "assistant", "content": "saw it"},
            _image_message("new picture"),
            {"role": "user", "content": "continue the task"},
        ]
        packed = compact_run_messages(messages, context_window=4096, max_tokens=256, task_text="continue the task")
        blob = " ".join(message_text(item) for item in packed["messages"])
        self.assertIn("Media omitted", blob)
        self.assertTrue(any(
            isinstance(item.get("content"), list) and any(part.get("type") == "image_url" for part in item["content"])
            for item in packed["messages"]
        ))

    def test_compaction_keeps_latest_media(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "watch this"},
            {
                "role": "user",
                "name": "tool_media",
                "content": [
                    {"type": "text", "text": "TOOL OUTPUT"},
                    {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,xx"}, "frames": 4},
                ],
            },
        ]
        packed = compact_run_messages(messages, context_window=4096, max_tokens=256, task_text="watch this")
        last = packed["messages"][-1]
        self.assertTrue(isinstance(last.get("content"), list))
        self.assertTrue(any(part.get("type") == "video_url" for part in last["content"]))

    def test_tool_media_is_not_treated_as_the_task(self):
        from context_budget import _task_index

        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "read the image"},
            {"role": "user", "name": "tool_media", "content": "read the image"},
        ]
        self.assertEqual(_task_index(messages, "read the image"), 1)


class ReplayAndPrepTests(unittest.TestCase):
    def test_tool_media_message_is_marked_as_tool_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "still.png"
            path.write_bytes(PNG_1X1)
            record = media_record_from_path(str(path))
            message = tool_media_message([record], True, False)
        self.assertEqual(message["name"], "tool_media")
        self.assertIn("TOOL OUTPUT", message["content"][0]["text"])
        self.assertEqual(message["content"][1]["type"], "image_url")

    def test_replay_reattaches_recent_tool_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "still.png"
            path.write_bytes(PNG_1X1)
            history = [
                {"role": "user", "content": "look at still.png"},
                {
                    "role": "assistant",
                    "content": "I read it.",
                    "metadata": {
                        "tool_trace": [{
                            "name": "read_file",
                            "arguments": {"path": str(path)},
                            "result": {"ok": True, "path": str(path), "media_kind": "image"},
                        }]
                    },
                },
            ]
            replayed = replay_history_media(history, True, False)
        self.assertEqual(replayed[-1]["name"], "tool_media")
        self.assertTrue(any(part.get("type") == "image_url" for part in replayed[-1]["content"]))

    def test_replayed_tool_media_survives_compaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "still.png"
            path.write_bytes(PNG_1X1)
            ref = media_ref_from_path(str(path))
            history = [
                {"role": "user", "content": "look at still.png"},
                {
                    "role": "assistant",
                    "content": "I read it.",
                    "metadata": {
                        "media": [ref],
                        "tool_trace": [{
                            "name": "read_file",
                            "arguments": {"path": str(path)},
                            "result": {"ok": True, "path": str(path), "media_kind": "image"},
                        }],
                    },
                },
            ]
            replayed = replay_history_media(history, True, False)
            messages = (
                [{"role": "system", "content": "sys"}]
                + replayed
                + [{"role": "user", "content": "what color was it?"}]
            )
            packed = compact_run_messages(
                messages,
                context_window=8192,
                max_tokens=256,
                task_text="what color was it?",
            )
        media_at = None
        tool_indexes = []
        for index, item in enumerate(packed["messages"]):
            if item.get("role") == "tool":
                tool_indexes.append(index)
            content = item.get("content")
            if isinstance(content, list) and any(part.get("type") in ("image_url", "video_url") for part in content):
                media_at = index
                self.assertEqual(item.get("name"), "tool_media")
        self.assertIsNotNone(media_at)
        if tool_indexes:
            self.assertTrue(all(index < media_at for index in tool_indexes))
        previous = packed["messages"][media_at - 1]
        self.assertIn(previous.get("role"), ("assistant", "tool", "user"))

    def test_live_tool_results_stay_before_replayed_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "still.png"
            path.write_bytes(PNG_1X1)
            record = media_record_from_path(str(path))
            media = tool_media_message([record], True, False)
            messages = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "look at still.png"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
                },
                {"role": "tool", "tool_call_id": "c1", "content": "image file"},
                media,
                {"role": "user", "content": "what color was it?"},
            ]
            packed = compact_run_messages(
                messages,
                context_window=8192,
                max_tokens=256,
                task_text="what color was it?",
            )
        roles = [(item.get("role"), item.get("name")) for item in packed["messages"]]
        tool_at = next(index for index, item in enumerate(packed["messages"]) if item.get("role") == "tool")
        media_at = next(index for index, item in enumerate(packed["messages"]) if item.get("name") == "tool_media")
        self.assertLess(tool_at, media_at)
        content = packed["messages"][media_at]["content"]
        self.assertTrue(any(part.get("type") == "image_url" for part in content))
        self.assertIn(("tool", None), roles)

    def test_hydrate_changed_mtime_degrades_to_a_text_note(self):
        ensure_upload_dir()
        stored = "mtime-check.png"
        dest = UPLOAD_DIR / stored
        dest.write_bytes(PNG_1X1)
        stat = dest.stat()
        public = {
            "id": stored,
            "name": "still.png",
            "kind": "image",
            "mime": "image/png",
            "size": stat.st_size,
            "mtime": stat.st_mtime,
        }
        fresh = hydrate_attachment(public)
        self.assertTrue(fresh.get("data_url"))
        later = stat.st_mtime + 2
        os.utime(dest, (later, later))
        changed = hydrate_attachment(public)
        dest.unlink(missing_ok=True)
        self.assertFalse(changed.get("data_url"))
        self.assertIn("changed", changed.get("note") or "")

    def test_hydrate_missing_mtime_requires_matching_size(self):
        ensure_upload_dir()
        stored = "mtime-missing.png"
        dest = UPLOAD_DIR / stored
        dest.write_bytes(PNG_1X1)
        stat = dest.stat()
        public = {
            "id": stored,
            "name": "still.png",
            "kind": "image",
            "mime": "image/png",
            "size": stat.st_size,
            "mtime": 0,
        }
        fresh = hydrate_attachment(public)
        self.assertTrue(fresh.get("data_url"))
        self.assertEqual(fresh.get("mtime"), dest.stat().st_mtime)
        dest.write_bytes(PNG_1X1 + b"stale")
        changed = hydrate_attachment(public)
        dest.unlink(missing_ok=True)
        self.assertFalse(changed.get("data_url"))
        self.assertIn("changed", changed.get("note") or "")

    def test_missing_file_degrades_to_a_text_note(self):
        record = media_record_from_path(str(Path(tempfile.gettempdir()) / "missing-codechat-media.png"))
        self.assertIsNotNone(record)
        self.assertFalse(record.get("data_url"))
        self.assertIn("missing", record.get("note") or "")
        content = build_user_content("see this", [record], True, False)
        self.assertIsInstance(content, str)
        self.assertIn("missing", content)

    def test_changed_file_degrades_to_a_text_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "still.png"
            path.write_bytes(PNG_1X1)
            record = media_record_from_path(str(path), expected={"size": 1, "mtime": 1, "name": "still.png"})
        self.assertFalse(record.get("data_url"))
        self.assertIn("changed", record.get("note") or "")

    def test_corrupt_image_returns_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.png"
            path.write_bytes(b"not-an-image")
            prepared = prepare_media_file(path, "image")
        self.assertFalse(prepared.get("ok"))
        self.assertTrue(prepared.get("error"))

    def test_bound_replay_drops_oldest_media(self):
        history = [_image_message(f"img{index}") for index in range(6)]
        bound = bound_history_media(history, keep=2)
        kept = sum(1 for item in bound if isinstance(item.get("content"), list))
        self.assertEqual(kept, 2)
        self.assertIn("replay limit", bound[0]["content"])

    def test_strip_media_parts_leaves_a_note(self):
        cleaned = strip_media_parts([_image_message("look")], "[Media omitted]")
        self.assertIsInstance(cleaned[0]["content"], str)
        self.assertIn("Media omitted", cleaned[0]["content"])

    def test_orphan_tool_media_is_dropped_without_a_prior_turn(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "name": "tool_media", "content": "TOOL OUTPUT"},
        ]
        kept = drop_orphan_tools(messages)
        self.assertEqual([item.get("name") for item in kept], [None])

    @unittest.skipUnless(ffmpeg_bin(), "ffmpeg is required for video prep")
    def test_tiny_png_prepares_without_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "still.png"
            path.write_bytes(PNG_1X1)
            prepared = prepare_media_file(path, "image")
        self.assertTrue(prepared.get("ok"))
        self.assertTrue(prepared.get("data_url", "").startswith("data:image/"))


if __name__ == "__main__":
    unittest.main()
