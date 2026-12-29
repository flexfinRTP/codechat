import json
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import agent
from context_budget import compact_run_messages
from harness_guard import (
    HEARTBEAT,
    TRUNCATED_CALL_ERROR,
    TRUNCATED_PLAN_ERROR,
    StreamStalled,
    clip_block,
    coerce_tool_arguments,
    encode_tool_result,
    newest_within,
    stitch,
    watch_stream,
)
from tools import ToolRuntime


def chunk(content=None, finish=None, tool=None):
    delta = SimpleNamespace(content=content, tool_calls=[tool] if tool else None, reasoning_content=None, reasoning=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish, message=None)], usage=None)


def tool_delta(name, arguments):
    return SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name=name, arguments=arguments))


def run(streams, rounds=8):
    state = agent.create_run()
    try:
        with patch.object(agent, "stream_completion", lambda *args: streams()):
            return list(agent.run_agent(
                client=None,
                settings={"model": "t", "max_tokens": 64, "temperature": 0, "context_window": 16384,
                          "base_url": "http://127.0.0.1:9/v1", "max_tool_rounds": rounds, "vision_mode": "off"},
                system_prompt="sys", history=[], user_message={"role": "user", "content": "write a.py"},
                runtime=SimpleNamespace(execute=lambda name, args: {"ok": True, "items": []}),
                run=state, stage_change=lambda *args: staged.append(args) or {}, read_original=lambda path: "",
            ))
    finally:
        agent.finish_run(state.run_id)


staged = []


class GuardTests(unittest.TestCase):
    def test_watchdog_raises_on_silent_stream(self):
        def silent():
            time.sleep(2)
            yield 1

        seen = []
        with self.assertRaises(StreamStalled):
            for item in watch_stream(silent, threading.Event(), 0.6, 0.6, heartbeat=0.2):
                seen.append(item)
        self.assertIn(HEARTBEAT, seen)

    def test_cancel_ends_a_silent_stream(self):
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(list(watch_stream(lambda: iter([1]), cancel)), [])

    def test_stitch_continues_code_without_breaking_lines(self):
        joined = stitch("```python:a.py\ndef total(values):\n    return su", "```python\nm(values)\n```")
        self.assertIn("return sum(values)", joined)

    def test_cut_file_is_staged_once_and_whole(self):
        staged.clear()
        parts = [[chunk("```python:a.py\nx = 1\ny = ", "length")], [chunk("2\n```", "stop")]]
        events = run(lambda: parts.pop(0) if parts else [chunk("done", "stop")])
        self.assertEqual([args[2] for args in staged], ["x = 1\ny = 2"])
        self.assertIn("y = 2", [e for e in events if e["type"] == "done"][-1]["response"])

    def test_truncated_tool_call_does_not_run(self):
        calls = [[chunk(tool=tool_delta("write_file", '{"path": "a.py", "content": "x'), finish="length")]]
        events = run(lambda: calls.pop(0) if calls else [chunk("done", "stop")])
        result = [e for e in events if e["type"] == "tool_result"][0]["result"]
        self.assertEqual(result["error"], TRUNCATED_CALL_ERROR)

    def test_tool_arguments_repair_common_json_mistakes(self):
        self.assertEqual(
            coerce_tool_arguments('{"tasks":[{"title":"Scan","status":"in_progress"},]}', "update_plan")["tasks"][0]["title"],
            "Scan",
        )
        self.assertEqual(
            coerce_tool_arguments('"{\\"merge\\": true, \\"tasks\\": [{\\"title\\": \\"Scan\\", \\"status\\": \\"pending\\"}]}"', "update_plan")["tasks"][0]["title"],
            "Scan",
        )
        repaired = coerce_tool_arguments('{"tasks":[{"title":"Scan chip","status":"in_progress"}', "update_plan")
        self.assertEqual(repaired["tasks"][0]["title"], "Scan chip")
        self.assertEqual(coerce_tool_arguments('{"path": "a.py", "content": "x', "write_file"), {})

    def test_broken_update_plan_uses_plan_error_and_stops_retrying(self):
        calls = [[chunk(tool=tool_delta("update_plan", "<<<"), finish="tool_calls")]]
        events = run(lambda: calls.pop(0) if calls else [chunk(tool=tool_delta("update_plan", "<<<"), finish="tool_calls")], rounds=8)
        results = [e for e in events if e["type"] == "tool_result"]
        self.assertGreaterEqual(len(results), 1)
        self.assertEqual(results[0]["result"]["error"], TRUNCATED_PLAN_ERROR)
        self.assertLessEqual(len(results), 2)

    def test_repeated_call_stops_the_loop(self):
        events = run(lambda: [chunk(tool=tool_delta("list_dir", '{"path": "."}'), finish="tool_calls")], rounds=20)
        self.assertEqual(sum(e["type"] == "tool_result" for e in events), 5)

    def test_tool_result_stays_valid_json(self):
        text = "\n".join(f"line {n}" for n in range(3000))
        encoded = encode_tool_result({"ok": True, "content": text, "start_line": 1}, 3000)
        data = json.loads(encoded)
        self.assertLessEqual(len(encoded), 3000)
        self.assertTrue(data["truncated"])
        self.assertGreater(data["next_start_line"], 1)

    def test_append_file_extends_pending_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = ToolRuntime(tmp, {}, lambda *args: {}, 5, lambda command: True)
            runtime.execute("write_file", {"path": "a.py", "content": "one\n"})
            result = runtime.execute("append_file", {"path": "a.py", "content": "two\n"})
            self.assertEqual(result["total_lines"], 2)

    def test_long_history_is_summarized_once_and_reused(self):
        history = [{"role": "user" if n % 2 == 0 else "assistant", "content": f"turn {n} " + "word " * 300} for n in range(40)]
        prompts = []

        def fake(client, settings, messages, use_tools):
            prompts.append(messages)
            return iter([chunk("Goal: ship the parser", "stop")])

        def turn(session):
            state = agent.create_run()
            try:
                with patch.object(agent, "stream_completion", fake):
                    return list(agent.run_agent(
                        None, {"model": "t", "max_tokens": 512, "temperature": 0, "context_window": 8192,
                               "base_url": "http://127.0.0.1:9/v1", "max_tool_rounds": 2},
                        "sys", history, {"role": "user", "content": "go on"},
                        SimpleNamespace(execute=None), state, None, None, None, session))
            finally:
                agent.finish_run(state.run_id)

        recap = [e for e in turn({}) if e["type"] == "recap"][0]
        self.assertIn("ship the parser", recap["text"])
        prompts.clear()
        again = turn({"recap": recap["text"], "recap_upto": recap["upto"]})
        self.assertFalse([e for e in again if e["type"] == "recap"])
        self.assertIn("ship the parser", prompts[0][0]["content"])

    def test_prompt_blocks_stay_bounded(self):
        items = [{"content": str(n) * 100} for n in range(10)]
        self.assertEqual(newest_within(items, 250), items[-2:])
        self.assertIn("use read_file", clip_block("x" * 500, 100, "use read_file for the rest"))

    def test_stop_kills_a_running_command_and_its_children(self):
        import sys
        from terminal import run_command

        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "child_finished.txt")
            script = os.path.join(tmp, "slow.py")
            with open(script, "w") as handle:
                handle.write(f"import time\ntime.sleep(6)\nopen({marker!r}, 'w').close()\n")
            cancel = threading.Event()
            threading.Timer(0.8, cancel.set).start()
            started = time.monotonic()
            result = run_command(f'"{sys.executable}" "{script}"', tmp, 30, cancel)
            self.assertTrue(result.get("stopped"))
            self.assertLess(time.monotonic() - started, 5)
            time.sleep(6)
            self.assertFalse(os.path.exists(marker))

    def test_timed_out_command_reports_and_returns(self):
        import sys
        from terminal import run_command

        with tempfile.TemporaryDirectory() as tmp:
            result = run_command(f'"{sys.executable}" -c "import time; time.sleep(20)"', tmp, 1)
            self.assertTrue(result.get("timed_out"))
            self.assertIn("timed out", result["error"])

    def test_stop_during_a_tool_ends_the_run(self):
        state = agent.create_run()
        started = threading.Event()

        def slow_tool(name, args):
            started.set()
            state.cancel.wait(10)
            return {"ok": False, "error": "stopped"}

        streams = [[chunk(tool=tool_delta("run_command", '{"command": "sleep 30"}'), finish="tool_calls")]]
        events = []
        try:
            with patch.object(agent, "stream_completion", lambda *args: streams.pop(0) if streams else [chunk("x", "stop")]):
                threading.Timer(1.0, state.cancel.set).start()
                for event in agent.run_agent(
                    None, {"model": "t", "max_tokens": 64, "temperature": 0, "context_window": 16384,
                           "base_url": "http://127.0.0.1:9/v1", "max_tool_rounds": 4},
                    "sys", [], {"role": "user", "content": "run it"},
                    SimpleNamespace(execute=slow_tool, cancel=None), state, lambda *a: {}, lambda p: "",
                ):
                    events.append(event)
        finally:
            agent.finish_run(state.run_id)
        self.assertTrue(started.is_set())
        self.assertEqual(events[-1]["type"], "stopped")

    def test_compaction_keeps_task_and_drops_no_orphans(self):
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "TASK " * 50}]
        for n in range(30):
            messages.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{n}", "type": "function", "function": {"name": "write_file",
                 "arguments": json.dumps({"path": "a.py", "content": "z" * 3000})}}]})
            messages.append({"role": "tool", "tool_call_id": f"c{n}", "content": "ok " * 100})
        packed = compact_run_messages(messages, 4096, 1024, task_text="TASK " * 50)["messages"]
        ids = {call["id"] for m in packed for call in m.get("tool_calls") or []}
        self.assertTrue(all(m["tool_call_id"] in ids for m in packed if m["role"] == "tool"))
        self.assertTrue(any(str(m.get("content")).startswith("TASK") for m in packed))


if __name__ == "__main__":
    unittest.main()
