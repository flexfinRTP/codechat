import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from attachments import build_user_content, hydrate_attachment
from context_budget import compact_run_messages, fit_context
from session_memory import (
    format_session_memory,
    merge_todos,
    should_resume_plan,
    summarize_history,
    update_session_after_run,
)
from harness_db import HarnessDatabase
from patches import apply_hunks, apply_search_replace, apply_unified_diff, hunks_from_texts, make_unified_diff
from settings_store import SettingsStore
from terminal import is_destructive, run_command
from thinking import split_thinking
from agent import (
    _accumulate_tool_delta,
    conversation_run,
    create_run,
    cutoff_summary,
    finish_run,
    list_active_runs,
    run_agent,
    seed_plan,
    should_keep_going,
)
from tools import ToolRuntime, parse_text_tool_calls, parse_tool_arguments, resolve_in_workspace, strip_tool_markup
from database import ConversationDatabase


class PatchTests(unittest.TestCase):
    def test_search_replace_and_unified_diff_round_trip(self):
        original = "alpha\nbeta\ngamma\n"
        proposed = apply_search_replace(original, "beta", "BETA")
        self.assertEqual(proposed, "alpha\nBETA\ngamma\n")
        diff = make_unified_diff("demo.txt", original, proposed)
        self.assertEqual(apply_unified_diff(original, diff), proposed)

    def test_selected_hunks_apply_independently(self):
        original = "one\ntwo\nthree\nfour\n"
        proposed = "one\nTWO\nthree\nFOUR\n"
        hunks = hunks_from_texts(original, proposed)
        self.assertGreaterEqual(len(hunks), 1)
        applied = apply_hunks(original, hunks, [hunks[0]["id"]])
        self.assertIn("TWO", applied)

    def test_apply_hunks_preserves_missing_trailing_newline(self):
        original = "alpha\nbeta"
        proposed = apply_search_replace(original, "beta", "BETA")
        hunks = hunks_from_texts(original, proposed)
        self.assertEqual(apply_hunks(original, hunks), proposed)
        self.assertFalse(apply_hunks(original, hunks).endswith("\n"))


class ThinkingAndBudgetTests(unittest.TestCase):
    def test_split_thinking_tags(self):
        visible, thinking = split_thinking("<think>plan</think>\nHello")
        self.assertEqual(visible, "Hello")
        self.assertEqual(thinking, "plan")

    def test_split_thinking_closing_tag_without_open(self):
        visible, thinking = split_thinking("inspect files</think>\nDone")
        self.assertEqual(visible, "Done")
        self.assertEqual(thinking, "inspect files")

    def test_budget_drops_old_history(self):
        history = [{"role": "user", "content": "old " * 200}, {"role": "assistant", "content": "reply " * 200}]
        fitted = fit_context(
            "system",
            history,
            {"role": "user", "content": "latest"},
            context_window=256,
            max_tokens=64,
            base_url="http://127.0.0.1:9/v1",
        )
        self.assertTrue(fitted["dropped_messages"] >= 1)
        self.assertEqual(fitted["messages"][-1]["content"], "latest")

    def test_compact_keeps_task_and_fits_tool_trace(self):
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "build the app"},
        ]
        for index in range(12):
            messages.append({
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": f"c{index}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
            })
            messages.append({
                "role": "tool",
                "tool_call_id": f"c{index}",
                "content": ("file contents " * 400),
            })
        packed = compact_run_messages(
            messages,
            context_window=2048,
            max_tokens=256,
            extra_tokens=80,
            memory="Original task: build the app\n- read_file: ok app.py",
            task_text="build the app",
            aggressive=True,
        )
        self.assertTrue(packed["fits"])
        self.assertTrue(any(message.get("content") == "build the app" for message in packed["messages"]))
        self.assertIn("CACHED RUN MEMORY", packed["messages"][0]["content"])

    def test_fit_context_summarizes_dropped_history(self):
        history = [
            {"role": "user", "content": "Build a login page with sessions. " + ("detail " * 80)},
            {"role": "assistant", "content": "I will add auth.py and keep cookie sessions. " + ("reply " * 80)},
            {"role": "user", "content": "Also add logout. " + ("more " * 80)},
            {"role": "assistant", "content": "Logout is next after the cookie helper. " + ("text " * 80)},
        ]
        fitted = fit_context(
            "system",
            history,
            {"role": "user", "content": "continue the login work"},
            context_window=256,
            max_tokens=64,
            base_url="http://127.0.0.1:9/v1",
            prior_summary="",
            goal="Build a login page",
        )
        self.assertTrue(fitted["dropped_messages"] >= 1)
        system = fitted["messages"][0]["content"]
        self.assertTrue(fitted.get("summarized") or "Earlier conversation summary" in system or "SESSION MEMORY" in system)
        self.assertIn("login", system.lower())
        self.assertEqual(fitted["messages"][-1]["content"], "continue the login work")


class _Delta:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning_content = None
        self.reasoning = None


class _Choice:
    def __init__(self, content=None, finish_reason=None):
        self.delta = _Delta(content)
        self.finish_reason = finish_reason
        self.message = None


class _Chunk:
    def __init__(self, content=None, finish_reason=None):
        self.choices = [_Choice(content, finish_reason)]
        self.usage = None


class AgentContinueTests(unittest.TestCase):
    def test_length_cutoff_continues_and_returns_full_text(self):
        streams = [
            [_Chunk("partial ", None), _Chunk("file", "length")],
            [_Chunk(" contents complete", "stop")],
        ]

        def fake_stream(client, settings, messages, use_tools):
            return streams.pop(0)

        run = create_run()
        try:
            import agent as agent_mod
            original = agent_mod.stream_completion
            agent_mod.stream_completion = fake_stream
            events = list(run_agent(
                client=None,
                settings={
                    "model": "test",
                    "max_tokens": 32,
                    "temperature": 0,
                    "context_window": 4096,
                    "base_url": "http://127.0.0.1:9/v1",
                    "max_tool_rounds": 4,
                    "vision_mode": "off",
                },
                system_prompt="sys",
                history=[],
                user_message={"role": "user", "content": "write the file"},
                runtime=None,
                run=run,
                stage_change=lambda *args: {},
                read_original=lambda path: "",
            ))
        finally:
            agent_mod.stream_completion = original
            finish_run(run.run_id)
        done = [event for event in events if event.get("type") == "done"][-1]
        self.assertIn("partial file", done["response"])
        self.assertIn("contents complete", done["response"])
        self.assertTrue(done["response"].strip())

    def test_empty_model_output_still_returns_work(self):
        streams = [
            [_Chunk("", "stop")],
            [_Chunk("", "stop")],
            [_Chunk("", "stop")],
        ]

        def fake_stream(client, settings, messages, use_tools):
            return streams.pop(0) if streams else [_Chunk("", "stop")]

        run = create_run()
        try:
            import agent as agent_mod
            original = agent_mod.stream_completion
            agent_mod.stream_completion = fake_stream
            events = list(run_agent(
                client=None,
                settings={
                    "model": "test",
                    "max_tokens": 32,
                    "temperature": 0,
                    "context_window": 4096,
                    "base_url": "http://127.0.0.1:9/v1",
                    "max_tool_rounds": 3,
                    "vision_mode": "off",
                },
                system_prompt="sys",
                history=[],
                user_message={"role": "user", "content": "write the file"},
                runtime=None,
                run=run,
                stage_change=lambda *args: {},
                read_original=lambda path: "",
            ))
        finally:
            agent_mod.stream_completion = original
            finish_run(run.run_id)
        done = [event for event in events if event.get("type") == "done"][-1]
        self.assertTrue(done["response"].strip())
        self.assertIn("continue", done["response"].lower())

    def test_cutoff_summary_asks_to_continue(self):
        plan = seed_plan("build the app")
        text = cutoff_summary(plan, [{"name": "search", "result": {"ok": True, "path": "app.py"}}])
        self.assertIn("continue", text.lower())
        self.assertIn("build the app", text)
        self.assertFalse(should_keep_going("stop", "partial code", plan, [{"name": "search"}, {"name": "read_file"}, {"name": "search"}], False))
        self.assertTrue(should_keep_going("stop", "partial code", plan, [{"name": "search"}], True))
        self.assertTrue(should_keep_going("length", "partial code", plan, [], False))

    def test_reasoning_content_streams_as_thinking(self):
        chunk = _Chunk("Hello", "stop")
        chunk.choices[0].delta.reasoning_content = "look at the file"

        def fake_stream(client, settings, messages, use_tools):
            return [chunk]

        run = create_run()
        try:
            import agent as agent_mod
            original = agent_mod.stream_completion
            agent_mod.stream_completion = fake_stream
            events = list(run_agent(
                client=None,
                settings={
                    "model": "test",
                    "max_tokens": 32,
                    "temperature": 0,
                    "context_window": 4096,
                    "base_url": "http://127.0.0.1:9/v1",
                    "max_tool_rounds": 2,
                    "vision_mode": "off",
                },
                system_prompt="sys",
                history=[],
                user_message={"role": "user", "content": "say hello"},
                runtime=None,
                run=run,
                stage_change=lambda *args: {},
                read_original=lambda path: "",
            ))
        finally:
            agent_mod.stream_completion = original
            finish_run(run.run_id)
        thinking_events = [event for event in events if event.get("type") == "thinking"]
        done = [event for event in events if event.get("type") == "done"][-1]
        self.assertTrue(thinking_events)
        self.assertIn("look at the file", "".join(event.get("text") or "" for event in thinking_events))
        self.assertIn("look at the file", done["thinking"])
        self.assertIn("Hello", done["response"])


class SessionMemoryTests(unittest.TestCase):
    def test_merge_todos_keeps_open_steps(self):
        current = merge_todos([], [
            {"id": "1", "title": "Inspect auth", "status": "done"},
            {"id": "2", "title": "Add logout", "status": "in_progress"},
        ], merge=False)
        updated = merge_todos(current, [{"id": "2", "title": "Add logout", "status": "done"}], merge=True)
        self.assertEqual(updated[0]["status"], "done")
        self.assertEqual(updated[1]["status"], "done")
        resumed = merge_todos(updated, [{"title": "Write tests", "status": "pending"}], merge=True)
        self.assertEqual(len(resumed), 3)
        self.assertEqual(resumed[2]["title"], "Write tests")

    def test_summary_and_session_survive_long_chat(self):
        history = [
            {"role": "user", "content": "Create billing.py"},
            {"role": "assistant", "content": "Created billing.py with invoice totals.", "metadata": {"tool_trace": [{"name": "write_file", "arguments": {"path": "billing.py"}, "result": {"ok": True, "path": "billing.py"}}]}},
        ]
        summary = summarize_history(history, goal="Create billing")
        self.assertIn("billing.py", summary)
        self.assertIn("Create billing.py", summary)
        session = update_session_after_run(
            {},
            "Create billing.py",
            "Created billing.py with invoice totals.",
            [{"id": "1", "title": "Write billing.py", "status": "in_progress"}],
            [{"name": "write_file", "arguments": {"path": "billing.py"}, "result": {"ok": True, "path": "billing.py"}}],
            cutoff=True,
            history=history,
        )
        self.assertTrue(session["cutoff"])
        self.assertIn("billing.py", session["files"])
        self.assertTrue(should_resume_plan("continue", session, True))
        memory = format_session_memory(session)
        self.assertIn("Write billing.py", memory)
        self.assertIn("SESSION MEMORY", "SESSION MEMORY:\n" + memory)

    def test_conversation_metadata_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ConversationDatabase(str(Path(tmp) / "session.db"))
            try:
                conv_id = db.create_conversation("Long chat")
                saved = db.update_conversation_metadata(conv_id, {"session": {"goal": "Keep going", "plan": [{"id": "1", "title": "Finish API", "status": "pending"}]}})
                loaded = db.get_conversation_metadata(conv_id)
                self.assertEqual(loaded["session"]["goal"], "Keep going")
                self.assertEqual(saved["session"]["plan"][0]["title"], "Finish API")
            finally:
                db.close()


class ToolAndTerminalTests(unittest.TestCase):
    def test_workspace_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                resolve_in_workspace("..", tmp)

    def test_read_search_and_stage_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.py"
            path.write_text("print('one')\n", encoding="utf-8")
            staged = []

            def stage(target, original, proposed):
                staged.append((target, original, proposed))
                return {"id": 1, "path": target}

            runtime = ToolRuntime(tmp, {}, stage, 10, lambda command: True)
            read = runtime.execute("read_file", {"path": "app.py"})
            self.assertTrue(read["ok"])
            self.assertIn("print", read["content"])
            search = runtime.execute("search", {"query": "print"})
            self.assertEqual(len(search["matches"]), 1)
            patched = runtime.execute("apply_patch", {"path": "app.py", "old_string": "one", "new_string": "two"})
            self.assertTrue(patched["ok"])
            self.assertEqual(staged[0][2], "print('two')\n")
            self.assertEqual(path.read_text(encoding="utf-8"), "print('one')\n")

    def test_text_tool_call_parser(self):
        calls = parse_text_tool_calls('<tool_call>{"name":"read_file","arguments":{"path":"app.py"}}</tool_call>')
        self.assertEqual(calls[0]["name"], "read_file")
        self.assertEqual(calls[0]["arguments"]["path"], "app.py")
        self.assertEqual(strip_tool_markup('Plan\n<tool_call>{"name":"read_file"}</tool_call>'), "Plan")

    def test_streamed_tool_arguments_keep_repeated_json_fragments(self):
        class FunctionDelta:
            def __init__(self, name=None, arguments=None):
                self.name = name
                self.arguments = arguments

        class ToolDelta:
            def __init__(self, index=0, id=None, function=None):
                self.index = index
                self.id = id
                self.function = function

        store = {}
        fragments = [
            ToolDelta(0, "call-1", FunctionDelta("read_file", "{")),
            ToolDelta(0, None, FunctionDelta(None, '"path":')),
            ToolDelta(0, None, FunctionDelta(None, '"templates')),
            ToolDelta(0, None, FunctionDelta(None, "/index")),
            ToolDelta(0, None, FunctionDelta(None, ".html")),
            ToolDelta(0, None, FunctionDelta(None, '"')),
            ToolDelta(0, None, FunctionDelta(None, "}")),
        ]
        for fragment in fragments:
            _accumulate_tool_delta(store, fragment)
        parsed = parse_tool_arguments(store[0]["arguments"])
        self.assertEqual(store[0]["name"], "read_file")
        self.assertEqual(parsed, {"path": "templates/index.html"})

        store = {}
        full = '{"path": "templates/index.html"}'
        _accumulate_tool_delta(store, ToolDelta(0, "call-2", FunctionDelta("read_file", full)))
        _accumulate_tool_delta(store, ToolDelta(0, None, FunctionDelta(None, full)))
        self.assertEqual(parse_tool_arguments(store[0]["arguments"]), {"path": "templates/index.html"})

        store = {}
        plan_fragments = [
            ToolDelta(0, "call-3", FunctionDelta("update_plan", "{")),
            ToolDelta(0, None, FunctionDelta(None, '"tasks":')),
            ToolDelta(0, None, FunctionDelta(None, "[")),
            ToolDelta(0, None, FunctionDelta(None, '{"')),
            ToolDelta(0, None, FunctionDelta(None, "title")),
            ToolDelta(0, None, FunctionDelta(None, '":')),
            ToolDelta(0, None, FunctionDelta(None, ' "Identify target directory to list"')),
            ToolDelta(0, None, FunctionDelta(None, ",")),
            ToolDelta(0, None, FunctionDelta(None, ' "')),
            ToolDelta(0, None, FunctionDelta(None, "status")),
            ToolDelta(0, None, FunctionDelta(None, '":')),
            ToolDelta(0, None, FunctionDelta(None, ' "')),
            ToolDelta(0, None, FunctionDelta(None, "pending")),
            ToolDelta(0, None, FunctionDelta(None, '"')),
            ToolDelta(0, None, FunctionDelta(None, "}")),
            ToolDelta(0, None, FunctionDelta(None, "]")),
            ToolDelta(0, None, FunctionDelta(None, "}")),
        ]
        for fragment in plan_fragments:
            _accumulate_tool_delta(store, fragment)
        self.assertEqual(
            store[0]["arguments"],
            '{"tasks":[{"title": "Identify target directory to list", "status": "pending"}]}',
        )
        self.assertEqual(
            parse_tool_arguments(store[0]["arguments"], "update_plan"),
            {"tasks": [{"title": "Identify target directory to list", "status": "pending"}]},
        )

    def test_destructive_detection_and_echo(self):
        self.assertTrue(is_destructive("git reset --hard HEAD"))
        self.assertFalse(is_destructive("echo harness"))
        with tempfile.TemporaryDirectory() as tmp:
            result = run_command("echo harness", tmp, 10)
            self.assertEqual(result["exit_code"], 0)
            self.assertIn("harness", result["stdout"])


class SettingsAndCheckpointTests(unittest.TestCase):
    def test_settings_round_trip_and_checkpoint_restore_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ConversationDatabase(str(Path(tmp) / "test.db"))
            try:
                store = SettingsStore(db)
                saved = store.save({"temperature": 0.2, "context_window": 8192, "model": "local-model"})
                self.assertEqual(saved["temperature"], 0.2)
                self.assertEqual(saved["context_window"], 8192)
                self.assertEqual(saved["model"], "local-model")

                harness = HarnessDatabase(db)
                change = harness.stage_change(1, str(Path(tmp) / "a.txt"), "old\n", "new\n")
                self.assertEqual(change["status"], "pending")
                checkpoint_id = harness.add_checkpoint(1, str(Path(tmp) / "a.txt"), "old\n", "new\n", True)
                loaded = harness.get_checkpoint(checkpoint_id)
                self.assertEqual(loaded["previous_content"], "old\n")
                restaged = harness.stage_change(1, str(Path(tmp) / "a.txt"), "new\n", "newer\n")
                self.assertEqual(restaged["original_content"], "old\n")
                self.assertEqual(restaged["proposed_content"], "newer\n")
            finally:
                db.close()


class AttachmentTests(unittest.TestCase):
    def test_image_without_vision_stays_text_reference(self):
        content = build_user_content(
            "review this",
            [{"kind": "image", "name": "ui.png", "path": "uploads/ui.png", "data_url": "data:image/png;base64,xx"}],
            vision_enabled=False,
        )
        self.assertIsInstance(content, str)
        self.assertIn("ui.png", content)

    def test_image_with_vision_becomes_multimodal(self):
        content = build_user_content(
            "review this",
            [{"kind": "image", "name": "ui.png", "path": "uploads/ui.png", "data_url": "data:image/png;base64,xx"}],
            vision_enabled=True,
        )
        self.assertIsInstance(content, list)
        self.assertEqual(content[1]["type"], "image_url")

    def test_video_with_video_input_becomes_multimodal(self):
        content = build_user_content(
            "review this",
            [{"kind": "video", "name": "clip.mp4", "path": "uploads/clip.mp4", "data_url": "data:video/mp4;base64,xx"}],
            vision_enabled=True,
            video_enabled=True,
        )
        self.assertIsInstance(content, list)
        self.assertEqual(content[1]["type"], "video_url")

    def test_hydrate_missing_upload_keeps_record(self):
        record = hydrate_attachment({"id": "missing.png", "name": "ui.png", "kind": "image"})
        self.assertEqual(record["name"], "ui.png")
        self.assertEqual(record["data_url"], "")


class BackgroundRunTests(unittest.TestCase):
    def test_create_run_tracks_conversation_and_blocks_duplicate(self):
        first = create_run(41)
        second = create_run(42)
        try:
            self.assertEqual(conversation_run(41).run_id, first.run_id)
            self.assertEqual({item["conversation_id"] for item in list_active_runs()}, {41, 42})
            with self.assertRaises(ValueError):
                create_run(41)
        finally:
            finish_run(first.run_id)
            finish_run(second.run_id)
        self.assertIsNone(conversation_run(41))
        self.assertEqual(list_active_runs(), [])


class PrefillAndPlanTests(unittest.TestCase):
    def _settings(self):
        return {
            "model": "test",
            "max_tokens": 32,
            "temperature": 0,
            "context_window": 4096,
            "base_url": "http://127.0.0.1:9/v1",
            "max_tool_rounds": 2,
            "vision_mode": "off",
        }

    def test_simple_run_does_not_emit_seeded_user_text_plan(self):
        def fake_stream(client, settings, messages, use_tools):
            return [_Chunk("Hello there", "stop")]

        run = create_run()
        try:
            import agent as agent_mod
            original = agent_mod.stream_completion
            agent_mod.stream_completion = fake_stream
            events = list(run_agent(
                client=None,
                settings=self._settings(),
                system_prompt="sys",
                history=[],
                user_message={"role": "user", "content": "ok so hi"},
                runtime=None,
                run=run,
                stage_change=lambda *args: {},
                read_original=lambda path: "",
            ))
        finally:
            agent_mod.stream_completion = original
            finish_run(run.run_id)
        plan_events = [event for event in events if event.get("type") == "plan"]
        seeded = [
            event for event in plan_events
            if any((task.get("title") or "") == "ok so hi" for task in (event.get("tasks") or []))
        ]
        self.assertEqual(seeded, [])
        self.assertFalse(plan_events)

    def test_prefill_status_from_mocked_slots(self):
        from slot_status import model_wait_status

        status = model_wait_status(
            3,
            False,
            "http://127.0.0.1:9/v1",
            slots=[{
                "id": 1,
                "is_processing": True,
                "n_prompt_tokens": 5235,
                "n_prompt_tokens_processed": 1920,
                "n_prompt_tokens_cache": 128,
                "next_token": [{"n_decoded": 0}],
            }],
        )
        self.assertEqual(status["type"], "status")
        self.assertEqual(status["phase"], "prefill")
        self.assertEqual(status["message"], "Reading prompt 2048/5235")
        self.assertEqual(status["prompt_tokens"], 5235)
        self.assertEqual(status["prompt_processed"], 2048)
        self.assertEqual(status["prompt_cached"], 128)

        generating = model_wait_status(
            6,
            True,
            slots=[{
                "id": 1,
                "is_processing": True,
                "n_prompt_tokens": 5814,
                "n_prompt_tokens_processed": 1249,
                "n_prompt_tokens_cache": 4550,
                "next_token": [{"n_decoded": 15}],
            }],
        )
        self.assertEqual(generating["phase"], "waiting")
        self.assertIn("quiet", generating["message"])
        self.assertIn("prompt_tps", status)

        with patch("slot_status.fetch_slots", return_value=None):
            missing = model_wait_status(4, False, "http://127.0.0.1:9/v1")
        self.assertEqual(missing["phase"], "prefill")
        self.assertEqual(missing["message"], "Reading prompt (4s)")
        self.assertNotIn("quiet", missing["message"])

    def test_run_emits_prefill_status_while_waiting_for_first_token(self):
        def fake_stream(client, settings, messages, use_tools):
            time.sleep(1.2)
            return [_Chunk("Hello", "stop")]

        slot = {
            "id": 0,
            "is_processing": True,
            "n_prompt_tokens": 5235,
            "n_prompt_tokens_processed": 2038,
            "n_prompt_tokens_cache": 10,
            "next_token": [{"n_decoded": 0}],
        }
        run = create_run()
        try:
            import agent as agent_mod
            original = agent_mod.stream_completion
            agent_mod.stream_completion = fake_stream
            with patch("slot_status.fetch_slots", return_value=[slot]):
                events = list(run_agent(
                    client=None,
                    settings=self._settings(),
                    system_prompt="sys",
                    history=[],
                    user_message={"role": "user", "content": "ok so hi"},
                    runtime=None,
                    run=run,
                    stage_change=lambda *args: {},
                    read_original=lambda path: "",
                ))
        finally:
            agent_mod.stream_completion = original
            finish_run(run.run_id)
        prefill = [event for event in events if event.get("type") == "status" and event.get("phase") == "prefill"]
        self.assertTrue(prefill)
        self.assertEqual(prefill[0]["message"], "Reading prompt 2048/5235")
        self.assertFalse(any("quiet" in str(event.get("message") or "") for event in events if event.get("type") == "status"))


if __name__ == "__main__":
    unittest.main()
