"""Deterministic harness evals for patches, tools, budget, and thinking."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from paths import isolate_test_data

isolate_test_data()

from context_budget import fit_context
from session_memory import merge_todos, summarize_history
from patches import apply_search_replace, apply_unified_diff, make_unified_diff
from thinking import split_thinking
from harness_db import HarnessDatabase
from database import ConversationDatabase
from tools import ToolRuntime, parse_text_tool_calls, strip_tool_markup


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"{status} {name} {detail}".rstrip())
    return bool(condition)


def main() -> int:
    failed = 0
    original = "alpha\nbeta\n"
    proposed = apply_search_replace(original, "beta", "gamma")
    failed += not check("patch-round-trip", apply_unified_diff(original, make_unified_diff("f.txt", original, proposed)) == proposed)

    visible, thinking = split_thinking("<think>inspect files</think>\nDone")
    failed += not check("thinking-split", visible == "Done" and thinking == "inspect files")
    visible, thinking = split_thinking("inspect files</think>\nDone")
    failed += not check("thinking-split-close-only", visible == "Done" and thinking == "inspect files")

    fitted = fit_context("sys", [{"role": "user", "content": "x" * 4000}], {"role": "user", "content": "now"}, 1024, 128, "http://127.0.0.1:9/v1")
    failed += not check("budget-keeps-latest", fitted["messages"][-1]["content"] == "now")
    summary = summarize_history([
        {"role": "user", "content": "Add logout to auth.py"},
        {"role": "assistant", "content": "Logout still needs a cookie clear."},
    ], goal="Add logout")
    failed += not check("history-summary-keeps-goal", "logout" in summary.lower() and "auth.py" in summary)
    todos = merge_todos(
        [{"id": "1", "title": "Add logout", "status": "in_progress"}],
        [{"id": "1", "title": "Add logout", "status": "done"}],
        merge=True,
    )
    failed += not check("todo-merge-marks-done", todos[0]["status"] == "done")

    calls = parse_text_tool_calls('<tool_call>{"name":"search","arguments":{"query":"TODO"}}</tool_call>')
    failed += not check("text-tool-parse", calls and calls[0]["name"] == "search")

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "note.txt"
        target.write_text("keep\n", encoding="utf-8")
        runtime = ToolRuntime(tmp, {}, lambda *args: {"id": 1}, 5, lambda command: True)
        result = runtime.execute("write_file", {"path": "note.txt", "content": "changed\n"})
        failed += not check("write-stays-pending", result.get("pending") and target.read_text(encoding="utf-8") == "keep\n")

        db = ConversationDatabase(str(Path(tmp) / "eval.db"))
        try:
            harness = HarnessDatabase(db)
            first = harness.stage_change(1, str(target), "keep\n", "changed\n")
            second = harness.stage_change(1, str(target), "changed\n", "final\n")
            failed += not check("restage-keeps-original", second["original_content"] == "keep\n" and second["id"] == first["id"])
        finally:
            db.close()

    failed += not check("strip-tool-markup", strip_tool_markup("Done\n<tool_call>{}</tool_call>") == "Done")

    harness_js = (ROOT / "static" / "harness.js").read_text(encoding="utf-8")
    index_html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    failed += not check("reload-overlay-present", 'id="runtime-overlay"' in index_html)
    failed += not check("reload-blocks-chat", "if (runtimeBusy)" in harness_js and "Wait for the model reload to finish" in harness_js)

    agent_py = (ROOT / "agent.py").read_text(encoding="utf-8")
    failed += not check("status-not-model-round", "Model round" not in agent_py)
    failed += not check("run-hud-stats", 'id="processing-elapsed"' in index_html and "renderRunHud" in harness_js)
    failed += not check("session-plan-ui", 'id="session-plan"' in index_html and "renderSessionPlan" in harness_js)

    script_js = (ROOT / "static" / "script.js").read_text(encoding="utf-8")
    failed += not check("enter-sends-chat", "codeForm.requestSubmit()" in script_js and "e.shiftKey || e.altKey" in script_js)

    cases = json.loads((ROOT / "evals" / "media_output_cases.json").read_text(encoding="utf-8"))
    failed += not check("media-eval-cases-present", len(cases) >= 8)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
