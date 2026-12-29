"""Durable chat memory, todo lists, and extractive summaries for long sessions."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

from tokens import estimate_tokens, media_tokens, message_text

SESSION_MARK = "\n\nSESSION MEMORY:\n"
TODO_STATUSES = ("pending", "in_progress", "done", "cancelled")
OPEN_STATUSES = ("pending", "in_progress")
CONTINUE_WORDS = {"continue", "go on", "keep going", "resume"}
MAX_TODOS = 30
MAX_SUMMARY_CHARS = 3500
FILE_RE = re.compile(r"(?:[\w./\\-]+\.(?:py|js|ts|tsx|jsx|html|css|json|md|yml|yaml|toml|rs|go|java|c|cpp|h|cs|rb|php|sh|ps1|sql))", re.IGNORECASE)


def clip(text: str, limit: int) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


def empty_session() -> Dict[str, Any]:
    return {
        "goal": "",
        "summary": "",
        "plan": [],
        "files": [],
        "decisions": [],
        "cutoff": False,
        "updated_turns": 0,
    }


def normalize_status(value: Any) -> str:
    status = str(value or "pending").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "complete": "done",
        "completed": "done",
        "finished": "done",
        "doing": "in_progress",
        "active": "in_progress",
        "current": "in_progress",
        "inprogress": "in_progress",
        "canceled": "cancelled",
        "skip": "cancelled",
        "skipped": "cancelled",
    }
    status = aliases.get(status, status)
    return status if status in TODO_STATUSES else "pending"


def normalize_todos(raw: Any) -> List[dict]:
    if isinstance(raw, dict):
        raw = raw.get("tasks") or raw.get("todos") or raw.get("plan") or raw.get("steps") or []
    if isinstance(raw, str):
        raw = [line.strip() for line in raw.splitlines() if line.strip()]
    if not isinstance(raw, list):
        return []
    todos: List[dict] = []
    seen = set()
    for index, item in enumerate(raw[:MAX_TODOS], start=1):
        todo_id = ""
        explicit_id = False
        title = ""
        status = "pending"
        if isinstance(item, str):
            title = item.lstrip("-* ").strip()
            lowered = title.lower()
            if lowered.startswith("[x]"):
                status = "done"
                title = title[3:].strip()
            elif lowered.startswith("[~]") or lowered.startswith("[>]"):
                status = "in_progress"
                title = title[3:].strip()
            elif lowered.startswith("[-]"):
                status = "cancelled"
                title = title[3:].strip()
            elif lowered.startswith("[ ]"):
                title = title[3:].strip()
        elif isinstance(item, dict):
            if item.get("id") not in (None, ""):
                todo_id = str(item.get("id"))
                explicit_id = True
            title = str(item.get("title") or item.get("task") or item.get("content") or item.get("step") or "").strip()
            status = normalize_status(item.get("status"))
        else:
            continue
        if not title:
            continue
        if not todo_id:
            todo_id = str(index)
        if todo_id in seen:
            todo_id = str(len(todos) + 1)
            explicit_id = False
        seen.add(todo_id)
        todos.append({"id": todo_id, "title": title[:240], "status": status, "explicit_id": explicit_id})
    filled = _single_in_progress(todos)
    for todo in filled:
        todo.pop("explicit_id", None)
    return filled


def _single_in_progress(todos: List[dict]) -> List[dict]:
    seen_active = False
    for todo in todos:
        if todo.get("status") != "in_progress":
            continue
        if seen_active:
            todo["status"] = "pending"
        else:
            seen_active = True
    return todos


def open_todos(plan: List[dict]) -> List[dict]:
    return [todo for todo in plan if todo.get("status") in OPEN_STATUSES]


def _normalize_todos_keep_flags(raw: Any) -> List[dict]:
    if isinstance(raw, dict):
        raw = raw.get("tasks") or raw.get("todos") or raw.get("plan") or raw.get("steps") or []
    if isinstance(raw, str):
        raw = [line.strip() for line in raw.splitlines() if line.strip()]
    if not isinstance(raw, list):
        return []
    flagged = []
    for item in raw[:MAX_TODOS]:
        explicit = isinstance(item, dict) and item.get("id") not in (None, "")
        normalized = normalize_todos([item])
        if not normalized:
            continue
        todo = dict(normalized[0])
        todo["explicit_id"] = explicit
        flagged.append(todo)
    return flagged


def merge_todos(existing: List[dict], incoming: Any, merge: bool = True) -> List[dict]:
    current = normalize_todos(existing)
    updates = _normalize_todos_keep_flags(incoming)
    if not updates:
        return current
    cleaned_updates = [{k: v for k, v in item.items() if k != "explicit_id"} for item in updates]
    if not merge or not current:
        return normalize_todos(cleaned_updates)
    by_id = {todo["id"]: dict(todo) for todo in current}
    by_title = {todo["title"].lower(): todo["id"] for todo in current}
    order = [todo["id"] for todo in current]
    next_id = max([int(todo["id"]) for todo in current if str(todo["id"]).isdigit()] + [0]) + 1
    for item in updates:
        todo_id = str(item.get("id") or "")
        title_key = item["title"].lower()
        if title_key in by_title:
            matched = by_title[title_key]
            by_id[matched]["status"] = item["status"]
            by_id[matched]["title"] = item["title"]
            continue
        if item.get("explicit_id") and todo_id in by_id:
            old_title = by_id[todo_id]["title"].lower()
            by_id[todo_id]["title"] = item["title"]
            by_id[todo_id]["status"] = item["status"]
            by_title.pop(old_title, None)
            by_title[title_key] = todo_id
            continue
        todo_id = str(next_id)
        next_id += 1
        by_id[todo_id] = {"id": todo_id, "title": item["title"], "status": item["status"]}
        by_title[title_key] = todo_id
        order.append(todo_id)
    merged = [by_id[todo_id] for todo_id in order if todo_id in by_id][:MAX_TODOS]
    return _single_in_progress(merged)


def format_todo_list(plan: List[dict]) -> str:
    if not plan:
        return "- No task list yet"
    marks = {
        "done": "[x]",
        "in_progress": "[~]",
        "cancelled": "[-]",
        "pending": "[ ]",
    }
    lines = []
    for todo in plan:
        mark = marks.get(todo.get("status") or "pending", "[ ]")
        lines.append(f"- {mark} {todo.get('id')}: {todo.get('title')}")
    return "\n".join(lines)


def files_from_trace(tool_trace: Iterable[dict]) -> List[str]:
    files: List[str] = []
    for item in tool_trace or []:
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        for candidate in (result.get("path"), arguments.get("path"), result.get("command")):
            text = str(candidate or "").strip()
            if not text:
                continue
            if candidate == result.get("command"):
                for match in FILE_RE.findall(text):
                    if match not in files:
                        files.append(match)
                continue
            if text not in files:
                files.append(text)
    return files[:40]


def files_from_text(text: str) -> List[str]:
    found = []
    for match in FILE_RE.findall(text or ""):
        if match not in found:
            found.append(match)
    return found[:20]


def _message_record(message: dict) -> Dict[str, Any]:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    text = message_text(message) if "content" in message or message.get("tool_calls") else str(message.get("content") or "")
    if media_tokens(message):
        text = (text + "\n[media]").strip()
    return {
        "role": message.get("role") or "",
        "content": text,
        "metadata": metadata,
    }


def summarize_history(messages: List[dict], prior_summary: str = "", goal: str = "") -> str:
    records = [_message_record(message) for message in messages or []]
    lines: List[str] = []
    if goal:
        lines.append(f"Goal: {clip(goal, 400)}")
    if prior_summary:
        lines.append("Earlier summary:")
        lines.append(clip(prior_summary, 1200))
    files: List[str] = []
    decisions: List[str] = []
    if records:
        lines.append("Earlier turns:")
    pending_user = ""
    for record in records:
        role = record["role"]
        content = record["content"]
        metadata = record["metadata"]
        if role == "user":
            pending_user = content
            continue
        if role != "assistant":
            continue
        user_bit = clip(pending_user, 220) if pending_user else ""
        assistant_bit = clip(content, 280)
        if user_bit:
            lines.append(f"- User asked: {user_bit}")
        if assistant_bit:
            lines.append(f"- Assistant: {assistant_bit}")
        for path in files_from_trace(metadata.get("tool_trace") or []):
            if path not in files:
                files.append(path)
        for path in files_from_text(content):
            if path not in files:
                files.append(path)
        plan = normalize_todos(metadata.get("plan") or [])
        remaining = open_todos(plan)
        if remaining:
            lines.append("- Open todos then: " + "; ".join(todo["title"] for todo in remaining[:6]))
        pending_user = ""
    if pending_user:
        lines.append(f"- Latest user note: {clip(pending_user, 220)}")
    if files:
        lines.append("Files touched: " + ", ".join(files[:16]))
    if decisions:
        lines.append("Decisions: " + "; ".join(decisions[:8]))
    summary = "\n".join(line for line in lines if line).strip()
    if len(summary) > MAX_SUMMARY_CHARS:
        summary = summary[: MAX_SUMMARY_CHARS - 1].rstrip() + "…"
    return summary


def format_session_memory(session: Optional[Dict[str, Any]]) -> str:
    state = dict(empty_session())
    if session:
        state.update(session)
    plan = normalize_todos(state.get("plan") or [])
    lines = ["Keep this memory after older chat turns leave the live window."]
    if state.get("goal"):
        lines.append(f"Goal: {clip(state['goal'], 500)}")
    if state.get("summary"):
        lines.append("Conversation summary:")
        lines.append(str(state["summary"]).strip())
    if plan:
        lines.append("Task list:")
        lines.append(format_todo_list(plan))
    files = [str(path) for path in (state.get("files") or []) if path]
    if files:
        lines.append("Files touched: " + ", ".join(files[:20]))
    decisions = [str(item) for item in (state.get("decisions") or []) if item]
    if decisions:
        lines.append("Decisions:")
        for item in decisions[:8]:
            lines.append(f"- {clip(item, 200)}")
    if state.get("cutoff") and open_todos(plan):
        lines.append("The last run stopped with unfinished todos. Resume them unless the user changed the request.")
    return "\n".join(lines).strip()


def apply_session_to_system(system_prompt: str, session: Optional[Dict[str, Any]]) -> str:
    base = str(system_prompt or "")
    if SESSION_MARK in base:
        base = base.split(SESSION_MARK, 1)[0]
    memory = format_session_memory(session)
    if not memory or memory == "Keep this memory after older chat turns leave the live window.":
        return base
    return base + SESSION_MARK + memory


def split_system_memory(system_prompt: str) -> tuple[str, str]:
    text = str(system_prompt or "")
    marks = [mark for mark in (SESSION_MARK, "\n\nNESTED INSTRUCTIONS:\n", "\n\nCACHED RUN MEMORY:\n") if mark in text]
    if not marks:
        return text, ""
    first = min(text.find(mark) for mark in marks)
    return text[:first], text[first:]


def load_session(raw: Any) -> Dict[str, Any]:
    state = empty_session()
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            data = {}
    if isinstance(data, dict) and isinstance(data.get("session"), dict):
        data = data.get("session")
    if not isinstance(data, dict):
        return state
    state["goal"] = str(data.get("goal") or "")
    state["summary"] = str(data.get("summary") or "")
    state["plan"] = normalize_todos(data.get("plan") or data.get("todos") or [])
    state["files"] = [str(path) for path in (data.get("files") or []) if path][:40]
    state["decisions"] = [str(item) for item in (data.get("decisions") or []) if item][:12]
    state["cutoff"] = bool(data.get("cutoff"))
    state["updated_turns"] = int(data.get("updated_turns") or 0)
    if data.get("recap"):
        state["recap"] = str(data["recap"])
        state["recap_upto"] = int(data.get("recap_upto") or 0)
    return state


def is_continue_prompt(text: str) -> bool:
    lowered = (text or "").strip().lower().rstrip(".!")
    return lowered in CONTINUE_WORDS or lowered.startswith("continue ")


def should_resume_plan(prompt: str, session: Dict[str, Any], last_cutoff: bool = False) -> bool:
    plan = normalize_todos((session or {}).get("plan") or [])
    if not open_todos(plan):
        return False
    return bool(is_continue_prompt(prompt) or last_cutoff or (session or {}).get("cutoff"))


def update_session_after_run(
    session: Dict[str, Any],
    user_text: str,
    assistant_text: str,
    plan: List[dict],
    tool_trace: List[dict],
    cutoff: bool = False,
    history: Optional[List[dict]] = None,
) -> Dict[str, Any]:
    state = load_session(session)
    prompt = (user_text or "").strip()
    if prompt and not is_continue_prompt(prompt):
        if not state["goal"]:
            state["goal"] = clip(prompt, 500)
        elif open_todos(normalize_todos(plan)) and prompt.lower() not in state["goal"].lower():
            state["goal"] = clip(state["goal"] + " | " + prompt, 500)
    todos = normalize_todos(plan)
    if todos:
        state["plan"] = todos
    for path in files_from_trace(tool_trace) + files_from_text(assistant_text):
        if path not in state["files"]:
            state["files"].append(path)
    state["files"] = state["files"][:40]
    decision = clip(assistant_text, 240)
    if decision and not cutoff:
        if decision not in state["decisions"]:
            state["decisions"].append(decision)
        state["decisions"] = state["decisions"][-8:]
    records = list(history or [])
    last = records[-1] if records else {}
    last_text = last.get("content") if isinstance(last, dict) else ""
    if prompt and not (isinstance(last, dict) and last.get("role") == "user" and str(last_text or "").startswith(prompt[:80])):
        records.append({"role": "user", "content": prompt})
    records.append({
        "role": "assistant",
        "content": assistant_text or "",
        "metadata": {"plan": state["plan"], "tool_trace": tool_trace or []},
    })
    if len(records) >= 6 or estimate_tokens(state.get("summary") or "") > 0 or cutoff:
        state["summary"] = summarize_history(records[-16:], state.get("summary") or "", state.get("goal") or "")
    state["cutoff"] = bool(cutoff and open_todos(state["plan"]))
    state["updated_turns"] = int(state.get("updated_turns") or 0) + 1
    return state


def session_prompt_note(session: Dict[str, Any], resume: bool = False) -> str:
    plan = normalize_todos((session or {}).get("plan") or [])
    remaining = open_todos(plan)
    if not remaining and not resume:
        return ""
    lines = []
    if resume:
        lines.append("Continue the unfinished plan. Do not repeat finished work.")
    elif remaining:
        lines.append("This chat still has an open task list. Update it with update_plan as the work changes.")
    if remaining:
        lines.append("Still remaining:")
        for todo in remaining:
            lines.append(f"- {todo['title']}")
    finished = [todo for todo in plan if todo.get("status") == "done"]
    if finished:
        lines.append("Already finished:")
        for todo in finished:
            lines.append(f"- {todo['title']}")
    return "\n".join(lines)
