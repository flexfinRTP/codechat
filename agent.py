"""Streaming tool-calling agent loop for the local OpenAI-compatible server."""

from __future__ import annotations

import json
import re
import threading
import uuid
from typing import Any, Callable, Dict, Generator, List, Optional

from openai import OpenAI

from attachments import append_media_parts, media_record_from_path
from runtime_control import read_modalities
from context_budget import compact_run_messages, fit_context
from patches import hunks_from_texts, make_unified_diff
from thinking import extract_message_thinking, split_thinking
from tokens import estimate_tokens, message_text
from tools import TOOL_SCHEMAS, ToolRuntime, parse_text_tool_calls, parse_tool_arguments, strip_tool_markup

CONTINUE_PROMPT = (
    "Continue the same task from the cutoff. Do not repeat text already written. "
    "Keep using tools if work remains. When finished, give the complete files and code."
)
WRAP_UP_PROMPT = (
    "Finish the task now. Re-read any file you still need. Then give the complete final "
    "answer with all finished files and full code. Do not stop mid-file."
)
INCOMPLETE_MARKERS = (
    "still remaining",
    "next i will",
    "next i'll",
    "i'll continue",
    "i will continue",
    "to be continued",
    "not finished",
    "still need to",
    "in the next step",
)
OVERFLOW_MARKERS = (
    "context",
    "too long",
    "exceed",
    "n_ctx",
    "maximum context",
    "prompt is too",
    "tokens exceed",
)

FENCE_FILE = re.compile(r"```(\w+)?(?::([^\n]+))?\n([\s\S]*?)```")
FENCE_DIFF = re.compile(r"```(?:diff|patch)\n([\s\S]*?)```", re.IGNORECASE)


class RunState:
    def __init__(self, run_id: str, conversation_id: Optional[int] = None):
        self.run_id = run_id
        self.conversation_id = conversation_id
        self.cancel = threading.Event()
        self.approval = threading.Event()
        self.approval_result = False
        self.pending_command = ""


RUNS: Dict[str, RunState] = {}
RUNS_LOCK = threading.Lock()


def create_run(conversation_id: Optional[int] = None) -> RunState:
    conv_id = int(conversation_id) if conversation_id is not None else None
    state = RunState(uuid.uuid4().hex, conv_id)
    with RUNS_LOCK:
        if conv_id is not None:
            for existing in RUNS.values():
                if existing.conversation_id == conv_id:
                    raise ValueError("This chat already has a run in progress")
        RUNS[state.run_id] = state
    return state


def get_run(run_id: str) -> Optional[RunState]:
    with RUNS_LOCK:
        return RUNS.get(run_id)


def conversation_run(conversation_id: int) -> Optional[RunState]:
    conv_id = int(conversation_id)
    with RUNS_LOCK:
        for state in RUNS.values():
            if state.conversation_id == conv_id:
                return state
    return None


def list_active_runs() -> List[Dict[str, Any]]:
    with RUNS_LOCK:
        return [
            {"run_id": state.run_id, "conversation_id": state.conversation_id}
            for state in RUNS.values()
        ]


def finish_run(run_id: str) -> None:
    with RUNS_LOCK:
        RUNS.pop(run_id, None)


def _delta_text(delta) -> str:
    content = getattr(delta, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(part.get("text") or "")
        return "".join(parts)
    return ""


def _accumulate_tool_delta(store: Dict[int, Dict[str, Any]], tool_delta, fallback_index: int = 0) -> None:
    index = getattr(tool_delta, "index", None)
    if index is None:
        index = fallback_index
    slot = store.setdefault(index, {"id": "", "name": "", "arguments": ""})
    if getattr(tool_delta, "id", None):
        slot["id"] = tool_delta.id
    function = getattr(tool_delta, "function", None)
    if function is not None:
        if getattr(function, "name", None):
            slot["name"] = function.name
        arguments = getattr(function, "arguments", None)
        if arguments:
            if isinstance(arguments, dict):
                slot["arguments"] = json.dumps(arguments, ensure_ascii=False)
            else:
                fragment = arguments if isinstance(arguments, str) else str(arguments)
                current = slot["arguments"] or ""
                if not current or fragment == current:
                    slot["arguments"] = fragment
                elif fragment.startswith(current):
                    # Some servers resend the arguments built so far.
                    slot["arguments"] = fragment
                elif current.startswith(fragment):
                    # Older/shorter snapshot of the same arguments.
                    pass
                else:
                    slot["arguments"] = current + fragment


def _tool_results_as_user(messages: List[dict]) -> List[dict]:
    converted = []
    for message in messages:
        if message.get("role") == "tool":
            converted.append({
                "role": "user",
                "content": f"Tool result ({message.get('tool_call_id')}):\n{message.get('content')}",
            })
        elif message.get("role") == "assistant" and message.get("tool_calls"):
            converted.append({
                "role": "assistant",
                "content": message.get("content") or "Calling tools.",
            })
        else:
            converted.append(message)
    return converted


def stream_completion(client: OpenAI, settings: dict, messages: List[dict], use_tools: bool):
    kwargs = {
        "model": settings["model"],
        "messages": messages,
        "max_tokens": settings["max_tokens"],
        "temperature": settings["temperature"],
        "stream": True,
    }
    if use_tools:
        kwargs["tools"] = TOOL_SCHEMAS
        kwargs["tool_choice"] = "auto"
    return client.chat.completions.create(**kwargs)


def normalize_plan(raw: Any) -> List[dict]:
    if isinstance(raw, dict):
        raw = raw.get("tasks") or raw.get("plan") or raw.get("steps") or []
    if isinstance(raw, str):
        raw = [line.strip() for line in raw.splitlines() if line.strip()]
    if not isinstance(raw, list):
        return []
    tasks = []
    for item in raw[:20]:
        if isinstance(item, str):
            title = item.lstrip("-* ").strip()
            status = "pending"
            lowered = title.lower()
            if lowered.startswith("[x]"):
                status = "done"
                title = title[3:].strip()
            elif lowered.startswith("[ ]"):
                title = title[3:].strip()
        elif isinstance(item, dict):
            title = str(item.get("title") or item.get("task") or item.get("step") or "").strip()
            status = str(item.get("status") or "pending").lower()
        else:
            continue
        if status in ("complete", "completed", "finished"):
            status = "done"
        if status != "done":
            status = "pending"
        if not title:
            continue
        tasks.append({"id": str(len(tasks) + 1), "title": title[:240], "status": status})
    return tasks


def pending_tasks(plan: List[dict]) -> List[dict]:
    return [task for task in plan if task.get("status") != "done"]


def seed_plan(task_text: str, resume_plan: Optional[List[dict]] = None) -> List[dict]:
    restored = normalize_plan(resume_plan or [])
    if restored:
        return restored
    title = (task_text or "").strip() or "Finish the request"
    return [{"id": "1", "title": title[:240], "status": "pending"}]


def incomplete_language(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in INCOMPLETE_MARKERS)


def should_keep_going(finish_reason: Optional[str], visible: str, plan: List[dict], tool_trace: List[dict], plan_updated: bool) -> bool:
    if finish_reason == "length" or incomplete_language(visible):
        return True
    if not pending_tasks(plan):
        return False
    if plan_updated:
        return True
    if not (visible or "").strip() and tool_trace:
        return True
    return len(tool_trace) >= 3


def fallback_output(task: str, plan: List[dict], tool_trace: List[dict], reason: str = "") -> str:
    lines = ["The run produced no final text, so here is the work record."]
    if reason:
        lines.append(reason)
    if task:
        lines.append(f"Request: {task[:500]}")
    if tool_trace:
        lines.append("")
        lines.append("### Work already done")
        for item in tool_trace[-12:]:
            result = item.get("result") if isinstance(item.get("result"), dict) else {}
            detail = result.get("path") or result.get("command") or result.get("error") or ""
            status = "ok" if result.get("ok", True) else "failed"
            lines.append(f"- {item.get('name')}: {status} {detail}".strip())
    if pending_tasks(plan):
        lines.append("")
        lines.append(cutoff_summary(plan, tool_trace))
    else:
        lines.append("Reply **continue** to retry this request.")
    return "\n".join(lines).strip()


def continue_from_plan(plan: List[dict]) -> str:
    lines = [
        "Continue automatically. Do not stop and do not repeat finished text.",
        "Remaining plan:",
    ]
    remaining = pending_tasks(plan)
    if not remaining:
        lines.append("- Finish the request with complete files and code")
    for task in remaining:
        lines.append(f"- {task['title']}")
    lines.append("Call update_plan as you finish steps. When every step is done, give the complete files and code.")
    return "\n".join(lines)


def cutoff_summary(plan: List[dict], tool_trace: List[dict]) -> str:
    remaining = pending_tasks(plan)
    finished = [task for task in plan if task.get("status") == "done"]
    lines = [
        "## Cut off — work still remaining",
        "I was cut off before this plan finished. Reply **continue** and I will resume the remaining steps.",
        "",
    ]
    if finished:
        lines.append("### Finished")
        for task in finished:
            lines.append(f"- {task['title']}")
        lines.append("")
    lines.append("### Still remaining")
    for task in remaining:
        lines.append(f"- {task['title']}")
    if tool_trace:
        lines.append("")
        lines.append("### Already done in this run")
        for item in tool_trace[-8:]:
            result = item.get("result") if isinstance(item.get("result"), dict) else {}
            detail = result.get("path") or result.get("command") or result.get("error") or ""
            status = "ok" if result.get("ok", True) else "failed"
            lines.append(f"- {item.get('name')}: {status} {detail}".strip())
    return "\n".join(lines).strip()


def resume_note(plan: List[dict]) -> str:
    lines = ["Continue the unfinished plan. Do not repeat finished work.", "", "Still remaining:"]
    remaining = pending_tasks(plan)
    if not remaining:
        lines.append("- Finish the previous request with complete files and code")
    for task in remaining:
        lines.append(f"- {task['title']}")
    finished = [task for task in plan if task.get("status") == "done"]
    if finished:
        lines.append("")
        lines.append("Already finished:")
        for task in finished:
            lines.append(f"- {task['title']}")
    return "\n".join(lines)


def tool_schema_tokens() -> int:
    return estimate_tokens(json.dumps(TOOL_SCHEMAS, ensure_ascii=False))


def is_overflow_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in OVERFLOW_MARKERS)


def run_memory_text(task: str, tool_trace: List[dict], visible_parts: List[str]) -> str:
    lines = [f"Original task: {task[:1200]}"]
    for item in tool_trace[-24:]:
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        status = "ok" if result.get("ok", True) else "failed"
        detail = result.get("path") or result.get("command") or result.get("error") or ""
        lines.append(f"- {item.get('name')}: {status} {detail}".strip())
    written = "\n\n".join(part for part in visible_parts if part).strip()
    if written:
        lines.append("Partial reply so far:\n" + written[-1500:])
    return "\n".join(lines)


def extract_fence_changes(text: str, read_original: Callable[[str], str], stage_change: Callable) -> List[dict]:
    staged = []
    for match in FENCE_DIFF.finditer(text or ""):
        diff_text = match.group(1)
        path_match = re.search(r"^\+\+\+ [ab]/(.+)$", diff_text, re.MULTILINE)
        if not path_match:
            continue
        path = path_match.group(1).strip()
        original = read_original(path)
        from patches import apply_unified_diff
        proposed = apply_unified_diff(original, diff_text)
        staged.append(stage_change(path, original, proposed))
    for match in FENCE_FILE.finditer(text or ""):
        language = (match.group(1) or "").lower()
        path = match.group(2)
        content = (match.group(3) or "").strip("\n")
        if not path or language in ("diff", "patch", "mermaid"):
            continue
        original = read_original(path)
        staged.append(stage_change(path, original, content))
    return staged


def run_agent(
    client: OpenAI,
    settings: dict,
    system_prompt: str,
    history: List[dict],
    user_message: dict,
    runtime: ToolRuntime,
    run: RunState,
    stage_change: Callable,
    read_original: Callable[[str], str],
    resume_plan: Optional[List[dict]] = None,
) -> Generator[Dict[str, Any], None, None]:
    fitted = fit_context(
        system_prompt,
        history,
        user_message,
        settings["context_window"],
        settings["max_tokens"],
        settings["base_url"],
    )
    yield {"type": "budget", **{k: fitted[k] for k in fitted if k != "messages" and k != "system"}}
    if not fitted["fits"]:
        yield {
            "type": "done",
            "response": "The prompt is larger than the context window even after caching. Shorten the request or raise context, then send it again.",
            "thinking": "",
            "tool_trace": [],
            "input_tokens": 0,
            "output_tokens": 0,
            "budget": {k: fitted[k] for k in fitted if k not in ("messages", "system")},
            "plan": [],
            "cutoff": False,
        }
        return

    messages = fitted["messages"]
    visible_parts: List[str] = []
    thinking_parts: List[str] = []
    tool_trace: List[dict] = []
    use_tools = True
    input_tokens = 0
    output_tokens = 0
    extra_tokens = tool_schema_tokens()
    task_text = message_text(user_message)
    max_rounds = int(settings["max_tool_rounds"])
    plan = seed_plan(task_text, resume_plan)
    plan_updated = bool(normalize_plan(resume_plan or []))
    empty_retries = 0
    yield {"type": "plan", "tasks": plan}

    def partial_state(collected: str, reasoning: str) -> Dict[str, str]:
        visible, tagged = split_thinking(collected)
        visible = strip_tool_markup(visible)
        parts = list(visible_parts)
        if visible:
            parts.append(visible)
        thoughts = list(thinking_parts)
        if tagged:
            thoughts.append(tagged)
        if reasoning:
            thoughts.append(reasoning)
        return {
            "response": "\n\n".join(part for part in parts if part).strip(),
            "thinking": "\n\n".join(part for part in thoughts if part).strip(),
        }

    def compact_now(aggressive: bool = False) -> Dict[str, Any]:
        memory = run_memory_text(task_text, tool_trace, visible_parts)
        packed = compact_run_messages(
            messages,
            settings["context_window"],
            settings["max_tokens"],
            extra_tokens=extra_tokens if use_tools else 0,
            memory=memory,
            task_text=task_text,
            aggressive=aggressive,
        )
        return packed

    round_index = 0
    finish_reason = None
    visible = ""
    for round_index in range(max_rounds):
        collected = ""
        reasoning = ""
        if run.cancel.is_set():
            stopped = partial_state(collected, reasoning)
            if pending_tasks(plan) and (plan_updated or tool_trace or stopped["response"]):
                stopped["response"] = (stopped["response"] + "\n\n" + cutoff_summary(plan, tool_trace)).strip()
            if not stopped["response"]:
                stopped["response"] = fallback_output(task_text, plan, tool_trace, "The run was stopped.")
            yield {"type": "stopped", **stopped, "tool_trace": tool_trace, "plan": plan, "cutoff": bool(pending_tasks(plan))}
            return

        packed = compact_now(aggressive=False)
        messages = packed["messages"]
        yield {
            "type": "budget",
            "used_tokens": packed["used_tokens"],
            "budget_tokens": packed["budget_tokens"],
            "context_window": packed["context_window"],
        }
        if packed["used_tokens"] > packed["budget_tokens"]:
            packed = compact_now(aggressive=True)
            messages = packed["messages"]
            yield {
                "type": "status",
                "phase": "compact",
                "round": round_index + 1,
                "max_rounds": max_rounds,
                "message": "Caching context and continuing",
            }

        yield {
            "type": "status",
            "phase": "generate" if round_index == 0 else "continue",
            "round": round_index + 1,
            "max_rounds": max_rounds,
            "message": "Generating" if round_index == 0 else "Continuing",
        }
        emitted_visible = ""
        emitted_thinking = ""
        tool_deltas: Dict[int, Dict[str, Any]] = {}
        finish_reason = None
        retried = False
        overflow_retries = 0
        message_tool_calls = []

        while True:
            try:
                stream = stream_completion(client, settings, messages, use_tools)
                message_tool_calls = []
                for chunk in stream:
                    if run.cancel.is_set():
                        stopped = partial_state(collected, reasoning)
                        if pending_tasks(plan) and (plan_updated or tool_trace or stopped["response"]):
                            stopped["response"] = (stopped["response"] + "\n\n" + cutoff_summary(plan, tool_trace)).strip()
                        if not stopped["response"]:
                            stopped["response"] = fallback_output(task_text, plan, tool_trace, "The run was stopped.")
                        yield {"type": "stopped", **stopped, "tool_trace": tool_trace, "plan": plan, "cutoff": bool(pending_tasks(plan))}
                        return
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finish_reason = choice.finish_reason or finish_reason
                    delta = choice.delta
                    message_obj = getattr(choice, "message", None)
                    if message_obj is not None and getattr(message_obj, "tool_calls", None):
                        message_tool_calls = list(message_obj.tool_calls)
                    piece = _delta_text(delta)
                    if piece:
                        collected += piece
                        visible, tagged = split_thinking(collected)
                        visible = strip_tool_markup(visible)
                        if tagged.startswith(emitted_thinking):
                            delta_thinking = tagged[len(emitted_thinking):]
                        else:
                            delta_thinking = tagged
                        if delta_thinking:
                            emitted_thinking = tagged
                            yield {"type": "thinking", "text": delta_thinking}
                        if visible.startswith(emitted_visible):
                            delta_visible = visible[len(emitted_visible):]
                        else:
                            delta_visible = visible
                        if delta_visible:
                            emitted_visible = visible
                            yield {"type": "token", "text": delta_visible}
                    reasoning_piece = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                    if reasoning_piece:
                        reasoning += reasoning_piece
                        yield {"type": "thinking", "text": reasoning_piece}
                    for tool_delta in getattr(delta, "tool_calls", None) or []:
                        _accumulate_tool_delta(tool_deltas, tool_delta)
                    usage = getattr(chunk, "usage", None)
                    if usage:
                        input_tokens = getattr(usage, "prompt_tokens", input_tokens) or input_tokens
                        output_tokens = getattr(usage, "completion_tokens", output_tokens) or output_tokens
                if not tool_deltas:
                    for index, tool_call in enumerate(message_tool_calls):
                        _accumulate_tool_delta(tool_deltas, tool_call, index)
                break
            except Exception as exc:
                if is_overflow_error(exc) and overflow_retries < 3:
                    overflow_retries += 1
                    packed = compact_now(aggressive=True)
                    messages = packed["messages"]
                    collected = ""
                    reasoning = ""
                    emitted_visible = ""
                    emitted_thinking = ""
                    tool_deltas = {}
                    yield {
                        "type": "status",
                        "phase": "compact",
                        "round": round_index + 1,
                        "max_rounds": max_rounds,
                        "message": "Context full; cached steps and retrying",
                    }
                    continue
                if use_tools and not retried:
                    retried = True
                    use_tools = False
                    messages = _tool_results_as_user(messages)
                    collected = ""
                    reasoning = ""
                    emitted_visible = ""
                    emitted_thinking = ""
                    tool_deltas = {}
                    yield {
                        "type": "status",
                        "phase": "tools_fallback",
                        "round": round_index + 1,
                        "max_rounds": max_rounds,
                        "message": "Switching tool mode",
                    }
                    continue
                partial = partial_state(collected, reasoning)
                response = partial["response"] or fallback_output(task_text, plan, tool_trace, str(exc))
                if pending_tasks(plan) and (plan_updated or tool_trace) and "Cut off — work still remaining" not in response:
                    response = (response + "\n\n" + cutoff_summary(plan, tool_trace)).strip()
                yield {
                    "type": "done",
                    "response": response,
                    "thinking": partial["thinking"],
                    "tool_trace": tool_trace,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "budget": {k: fitted[k] for k in fitted if k not in ("messages", "system")},
                    "plan": plan,
                    "cutoff": bool(pending_tasks(plan) and (plan_updated or tool_trace)),
                    "error": str(exc),
                }
                return

        visible, tagged = split_thinking(collected)
        visible = strip_tool_markup(visible)
        if tagged:
            thinking_parts.append(tagged)
        if reasoning:
            thinking_parts.append(reasoning)
        native_calls = []
        for index in sorted(tool_deltas):
            slot = tool_deltas[index]
            if slot["name"]:
                native_calls.append({
                    "id": slot["id"] or f"call-{round_index}-{index}",
                    "name": slot["name"],
                    "arguments": parse_tool_arguments(slot["arguments"]),
                })
        text_calls = [] if native_calls else parse_text_tool_calls(collected)
        calls = native_calls or text_calls

        if not calls:
            if visible:
                visible_parts.append(visible)
                extract_fence_changes(visible, read_original, stage_change)
            if not (visible or "").strip() and empty_retries < 2 and round_index + 1 < max_rounds:
                empty_retries += 1
                messages.append({"role": "assistant", "content": collected or "No text yet."})
                messages.append({"role": "user", "content": continue_from_plan(plan) if tool_trace or plan_updated else "Reply now with the complete answer, files, and code for the request."})
                yield {
                    "type": "status",
                    "phase": "continue",
                    "round": round_index + 1,
                    "max_rounds": max_rounds,
                    "message": "No final text yet; continuing",
                }
                continue
            if should_keep_going(finish_reason, visible, plan, tool_trace, plan_updated) and round_index + 1 < max_rounds:
                messages.append({"role": "assistant", "content": collected or visible or "Continuing the plan."})
                messages.append({"role": "user", "content": continue_from_plan(plan) if pending_tasks(plan) else CONTINUE_PROMPT})
                yield {
                    "type": "status",
                    "phase": "continue",
                    "round": round_index + 1,
                    "max_rounds": max_rounds,
                    "message": "Plan still has remaining steps; continuing",
                }
                yield {"type": "plan", "tasks": plan}
                continue
            if not plan_updated and len(tool_trace) < 3 and (visible or "").strip() and finish_reason != "length" and not incomplete_language(visible):
                for task in plan:
                    task["status"] = "done"
            break

        assistant_tool_message = {
            "role": "assistant",
            "content": visible or None,
            "tool_calls": [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {"name": call["name"], "arguments": json.dumps(call["arguments"])},
                }
                for call in calls
            ],
        }
        messages.append(assistant_tool_message)

        media_records = []
        for call in calls:
            if run.cancel.is_set():
                stopped = partial_state("", "")
                if pending_tasks(plan) and (plan_updated or tool_trace or stopped["response"]):
                    stopped["response"] = (stopped["response"] + "\n\n" + cutoff_summary(plan, tool_trace)).strip()
                if not stopped["response"]:
                    stopped["response"] = fallback_output(task_text, plan, tool_trace, "The run was stopped.")
                yield {"type": "stopped", **stopped, "tool_trace": tool_trace, "plan": plan, "cutoff": bool(pending_tasks(plan))}
                return
            yield {
                "type": "tool_start",
                "name": call["name"],
                "arguments": call["arguments"],
                "round": round_index + 1,
                "max_rounds": max_rounds,
            }
            if call["name"] == "update_plan":
                updated = normalize_plan(call["arguments"])
                if updated:
                    plan = updated
                    plan_updated = True
                result = {
                    "ok": True,
                    "tasks": plan,
                    "pending": [task["title"] for task in pending_tasks(plan)],
                }
                yield {"type": "plan", "tasks": plan}
            elif call["name"] == "run_command":
                command = (call["arguments"] or {}).get("command") or ""
                from terminal import is_destructive
                if is_destructive(command):
                    run.pending_command = command
                    run.approval.clear()
                    run.approval_result = False
                    yield {"type": "approval_required", "command": command, "run_id": run.run_id}
                    approved = run.approval.wait(timeout=300)
                    if run.cancel.is_set() or not approved or not run.approval_result:
                        result = {"ok": False, "error": "Command rejected or timed out", "command": command}
                    else:
                        result = runtime.execute(call["name"], call["arguments"])
                else:
                    result = runtime.execute(call["name"], call["arguments"])
            else:
                result = runtime.execute(call["name"], call["arguments"])
            tool_trace.append({"name": call["name"], "arguments": call["arguments"], "result": result})
            yield {"type": "tool_result", "name": call["name"], "result": result}
            messages.append({
                "role": "tool",
                "tool_call_id": call["id"],
                "content": json.dumps(result)[:20000],
            })
            media_kind = result.get("media_kind") if isinstance(result, dict) else None
            if call["name"] == "read_file" and media_kind in ("image", "video") and result.get("path"):
                record = media_record_from_path(result["path"])
                if record:
                    media_records.append(record)
        if media_records and settings.get("vision_mode") != "off":
            modalities = read_modalities(settings["base_url"])
            vision_on = settings.get("vision_mode") == "on" or modalities["vision"]
            video_on = settings.get("vision_mode") == "on" or modalities["video"]
            media_content = append_media_parts("", media_records, vision_on, video_on)
            if isinstance(media_content, list):
                messages.append({"role": "user", "content": media_content})
        packed = compact_now(aggressive=False)
        messages = packed["messages"]
    else:
        if visible:
            visible_parts.append(visible)
        yield {
            "type": "status",
            "phase": "limit",
            "round": max_rounds,
            "max_rounds": max_rounds,
            "message": "Round limit reached; writing the final answer",
        }

    response_text = "\n\n".join(part for part in visible_parts if part).strip()
    unfinished = bool(pending_tasks(plan) and (plan_updated or len(tool_trace) >= 3 or not response_text))
    needs_wrap = (not response_text) or unfinished or (
        bool(tool_trace) and round_index >= max_rounds - 1 and finish_reason == "length"
    )
    if needs_wrap and not run.cancel.is_set():
        messages.append({"role": "user", "content": WRAP_UP_PROMPT})
        packed = compact_now(aggressive=True)
        messages = packed["messages"]
        yield {
            "type": "status",
            "phase": "continue",
            "round": max_rounds,
            "max_rounds": max_rounds,
            "message": "Writing the complete final answer",
        }
        try:
            stream = stream_completion(client, settings, messages, False)
            collected = ""
            emitted_visible = ""
            for chunk in stream:
                if run.cancel.is_set():
                    break
                if not chunk.choices:
                    continue
                piece = _delta_text(chunk.choices[0].delta)
                if piece:
                    collected += piece
                    visible, tagged = split_thinking(collected)
                    visible = strip_tool_markup(visible)
                    delta_visible = visible[len(emitted_visible):] if visible.startswith(emitted_visible) else visible
                    if delta_visible:
                        emitted_visible = visible
                        yield {"type": "token", "text": delta_visible}
            visible, tagged = split_thinking(collected)
            visible = strip_tool_markup(visible)
            if tagged:
                thinking_parts.append(tagged)
            if visible:
                visible_parts.append(visible)
                extract_fence_changes(visible, read_original, stage_change)
        except Exception:
            pass

    response_text = "\n\n".join(part for part in visible_parts if part).strip()
    thinking_text = "\n\n".join(part for part in thinking_parts if part).strip()
    unfinished = bool(pending_tasks(plan) and (plan_updated or len(tool_trace) >= 3 or not response_text or incomplete_language(response_text)))
    if unfinished and "Cut off — work still remaining" not in response_text:
        summary = cutoff_summary(plan, tool_trace)
        response_text = (response_text + "\n\n" + summary).strip()
        yield {"type": "token", "text": "\n\n" + summary}
    if not response_text:
        response_text = fallback_output(task_text, plan, tool_trace)
        yield {"type": "token", "text": response_text}
    yield {"type": "plan", "tasks": plan}
    yield {
        "type": "done",
        "response": response_text,
        "thinking": thinking_text,
        "tool_trace": tool_trace,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "budget": {k: fitted[k] for k in fitted if k not in ("messages", "system")},
        "plan": plan,
        "cutoff": unfinished,
    }
