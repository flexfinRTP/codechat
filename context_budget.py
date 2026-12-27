"""Fit system prompt, history, and live tool traces into the model window."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from session_memory import SESSION_MARK, split_system_memory, summarize_history
from tokens import count_tokens, estimate_tokens, media_tokens, message_text

MEMORY_MARK = "\n\nCACHED RUN MEMORY:\n"
KEEP_RECENT_TOOLS = 4
KEEP_TAIL_MESSAGES = 8
KEEP_RECENT_HISTORY = 6


def _count(text: str, base_url: str) -> Tuple[int, str]:
    return count_tokens(text, base_url)


def message_blob(message: dict) -> str:
    parts = [message_text(message)]
    tool_calls = message.get("tool_calls")
    if tool_calls:
        parts.append(json.dumps(tool_calls, ensure_ascii=False))
    if message.get("tool_call_id"):
        parts.append(str(message.get("tool_call_id")))
    return "\n".join(part for part in parts if part)


def measure_messages(messages: List[dict], base_url: str) -> Tuple[int, str]:
    total = 0
    source = "server"
    for message in messages:
        count, part_source = _count(message_blob(message), base_url)
        total += count + media_tokens(message) + 4
        if part_source != "server":
            source = "estimate"
    return total, source


def estimate_messages(messages: List[dict], extra_tokens: int = 0) -> int:
    total = extra_tokens
    for message in messages:
        total += estimate_tokens(message_blob(message)) + media_tokens(message) + 4
    return total


def truncate_text(text: str, keep_tokens: int, keep_tail: bool = False) -> str:
    if keep_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= keep_tokens:
        return text
    keep_chars = max(160, keep_tokens * 3)
    if len(text) <= keep_chars:
        return text
    if keep_tail:
        return "[Earlier text cached out of the live window.]\n" + text[-keep_chars:]
    return text[:keep_chars] + "\n[Text cached out of the live window.]"


def media_parts(message: Dict[str, Any]) -> List[dict]:
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [
        part for part in content
        if isinstance(part, dict) and part.get("type") in ("image_url", "video_url", "input_video")
    ]


def set_message_text(message: Dict[str, Any], text: str) -> Dict[str, Any]:
    updated = dict(message)
    kept = media_parts(message)
    if kept:
        updated["content"] = [{"type": "text", "text": text}] + kept
    else:
        updated["content"] = text
    return updated


def drop_message_media(message: Dict[str, Any], note: str) -> Dict[str, Any]:
    updated = dict(message)
    content = message.get("content")
    if isinstance(content, list):
        text = "\n".join(
            part.get("text") or ""
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
        updated["content"] = (text + "\n" + note).strip()
    else:
        updated["content"] = ((str(content or "") + "\n" + note).strip())
    return updated


def evict_oldest_media(messages: List[dict], protected: Optional[set] = None) -> bool:
    protected = protected or set()
    for index, message in enumerate(messages):
        if index in protected:
            continue
        if media_parts(message):
            messages[index] = drop_message_media(
                message,
                "[Media omitted from the live window to fit the context budget. Re-read the file if you still need it.]",
            )
            return True
    return False


def apply_run_memory(messages: List[dict], memory: str) -> List[dict]:
    if not messages or messages[0].get("role") != "system":
        return messages
    working = [dict(message) for message in messages]
    base = str(working[0].get("content") or "")
    if MEMORY_MARK in base:
        base = base.split(MEMORY_MARK, 1)[0]
    if memory:
        working[0]["content"] = base + MEMORY_MARK + memory
    else:
        working[0]["content"] = base
    return working


def apply_history_summary(system_prompt: str, summary: str) -> str:
    text = str(system_prompt or "")
    marker = "\nEarlier conversation summary:\n"
    if marker in text:
        head, rest = text.split(marker, 1)
        cached = ""
        if MEMORY_MARK in rest:
            _, cached_body = rest.split(MEMORY_MARK, 1)
            cached = MEMORY_MARK + cached_body
        text = head + cached
    if not summary:
        return text.strip()
    block = marker + summary.strip()
    if MEMORY_MARK in text:
        head, cached_body = text.split(MEMORY_MARK, 1)
        return (head + block + MEMORY_MARK + cached_body).strip()
    if SESSION_MARK in text:
        return (text + block).strip()
    return (text + SESSION_MARK + "Earlier conversation summary:\n" + summary.strip()).strip()


def truncate_system_preserving_memory(system_prompt: str, keep_tokens: int) -> str:
    base, memory = split_system_memory(system_prompt)
    memory_tokens = estimate_tokens(memory)
    base_budget = max(200, keep_tokens - memory_tokens)
    trimmed_base = truncate_text(base, base_budget, keep_tail=False)
    if memory and estimate_tokens(trimmed_base + memory) > keep_tokens:
        memory = truncate_text(memory, max(180, keep_tokens - estimate_tokens(trimmed_base)), keep_tail=False)
    return (trimmed_base + memory).strip()


def _task_index(messages: List[dict], task_text: str) -> Optional[int]:
    if not task_text:
        return None
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") != "user":
            continue
        if messages[index].get("name") == "tool_media":
            continue
        if message_text(messages[index]) == task_text:
            return index
    return None


def elide_old_call_arguments(messages: List[dict], keep_recent: int = 2) -> None:
    """Shrink file bodies inside older tool calls; the files themselves hold the content."""
    indexes = [i for i, message in enumerate(messages) if message.get("tool_calls")]
    for index in indexes[:-keep_recent] if keep_recent else indexes:
        calls = []
        for call in messages[index]["tool_calls"]:
            function = dict(call.get("function") or {})
            try:
                args = json.loads(function.get("arguments") or "{}")
            except ValueError:
                args = {}
            for key, value in list(args.items()):
                if isinstance(value, str) and len(value) > 400:
                    args[key] = f"[{len(value)} chars removed from context; read_file shows the current file]"
            function["arguments"] = json.dumps(args)
            calls.append({**call, "function": function})
        messages[index] = {**messages[index], "tool_calls": calls}


def drop_orphan_tools(messages: List[dict]) -> List[dict]:
    """A tool result without its tool call is rejected by the chat template."""
    known: set = set()
    kept = []
    for message in messages:
        for call in message.get("tool_calls") or []:
            known.add(call.get("id"))
        if message.get("role") == "tool" and message.get("tool_call_id") not in known:
            continue
        kept.append(message)
    cleaned = []
    for index, message in enumerate(kept):
        if message.get("name") == "tool_media":
            previous = kept[index - 1] if index else None
            if not previous or previous.get("role") not in ("tool", "user", "assistant"):
                continue
        cleaned.append(message)
    return cleaned


def compact_run_messages(
    messages: List[dict],
    context_window: int,
    max_tokens: int,
    extra_tokens: int = 0,
    memory: str = "",
    task_text: str = "",
    aggressive: bool = False,
) -> Dict[str, Any]:
    reserved = max(256, min(max_tokens, context_window // 2))
    budget = max(512, context_window - reserved - extra_tokens)
    if aggressive:
        budget = max(512, int(budget * 0.8))
    working = apply_run_memory(messages, memory)
    cap = max(180, budget // (5 if aggressive else 3))
    dropped: List[dict] = []
    # Locate the task before truncation can change its text.
    task_index = _task_index(working, task_text)
    if estimate_messages(working, 0) > budget * 0.6:
        elide_old_call_arguments(working)

    for index, message in enumerate(working):
        role = str(message.get("role") or "")
        if role == "system":
            continue
        text = message_blob(message)
        limit = cap if role != "tool" else max(120, cap // 2)
        if index != task_index and estimate_tokens(text) > limit:
            working[index] = set_message_text(
                message,
                truncate_text(message_text(message), limit, keep_tail=role in {"tool", "assistant"}),
            )

    tool_indexes = [index for index, message in enumerate(working) if message.get("role") == "tool"]
    keep_tools = set(tool_indexes[-KEEP_RECENT_TOOLS:])
    for index in tool_indexes:
        if index in keep_tools:
            continue
        working[index] = set_message_text(
            working[index],
            truncate_text(message_text(working[index]), 80 if aggressive else 140, keep_tail=False),
        )

    def used() -> int:
        return estimate_messages(working, 0)

    start = 1 if working and working[0].get("role") == "system" else 0
    protected_media = {task_index} if task_index is not None else set()
    latest_media = next((index for index in range(len(working) - 1, -1, -1) if media_parts(working[index])), None)
    if latest_media is not None:
        protected_media.add(latest_media)
    if working:
        protected_media.add(len(working) - 1)
    while used() > budget and evict_oldest_media(working, protected_media):
        pass
    while used() > budget:
        drop_at = None
        protected_from = max(start, len(working) - KEEP_TAIL_MESSAGES)
        for index in range(start, protected_from):
            if task_index is not None and index == task_index:
                continue
            drop_at = index
            break
        if drop_at is None:
            break
        dropped.append(working.pop(drop_at))
        if task_index is not None and drop_at < task_index:
            task_index -= 1

    if dropped and working and working[0].get("role") == "system":
        summary = summarize_history(dropped)
        if summary:
            working[0] = set_message_text(
                working[0],
                apply_history_summary(str(working[0].get("content") or ""), summary),
            )

    if used() > budget:
        for index, message in enumerate(working):
            if message.get("role") == "tool":
                working[index] = set_message_text(
                    message,
                    truncate_text(message_text(message), 60 if aggressive else 100, keep_tail=False),
                )
            if used() <= budget:
                break
    latest_media = next((index for index in range(len(working) - 1, -1, -1) if media_parts(working[index])), None)
    protected_latest = {latest_media} if latest_media is not None else set()
    while used() > budget and evict_oldest_media(working, protected_latest):
        pass

    if used() > budget and working and working[0].get("role") == "system":
        system = str(working[0].get("content") or "")
        working[0] = set_message_text(
            working[0],
            truncate_system_preserving_memory(system, max(400, budget // 3)),
        )

    working = drop_orphan_tools(working)
    used_tokens = used()
    return {
        "messages": working,
        "used_tokens": used_tokens,
        "budget_tokens": budget,
        "context_window": context_window,
        "reserved_output_tokens": reserved,
        "fits": used_tokens <= budget,
        "compacted": True,
        "dropped_messages": len(dropped),
        "token_source": "estimate",
    }


def fit_context(
    system_prompt: str,
    history: List[dict],
    user_message: dict,
    context_window: int,
    max_tokens: int,
    base_url: str,
    prior_summary: str = "",
    goal: str = "",
    extra_tokens: int = 0,
) -> Dict[str, Any]:
    reserved = max(256, min(max_tokens, context_window // 2))
    if extra_tokens:
        reserved = min(reserved, max(256, context_window // 3))
    budget = max(512, context_window - reserved - extra_tokens)
    working_history = list(history)
    dropped: List[dict] = []
    system = system_prompt
    source = "server"
    summarized = False

    def pack() -> List[dict]:
        return [{"role": "system", "content": system}] + working_history + [user_message]

    used, source = measure_messages(pack(), base_url)
    while used > budget and evict_oldest_media(working_history):
        used, source = measure_messages(pack(), base_url)
    while used > budget and len(working_history) > KEEP_RECENT_HISTORY:
        dropped.append(working_history.pop(0))
        used, source = measure_messages(pack(), base_url)

    while used > budget and working_history:
        dropped.append(working_history.pop(0))
        used, source = measure_messages(pack(), base_url)
    while used > budget and evict_oldest_media(working_history):
        used, source = measure_messages(pack(), base_url)

    if dropped:
        summary = summarize_history(dropped, prior_summary, goal)
        if summary:
            system = apply_history_summary(system, summary)
            summarized = True
            used, source = measure_messages(pack(), base_url)

    trimmed_system = False
    if used > budget:
        overflow = used - budget
        system_tokens, sys_source = _count(system, base_url)
        if sys_source != "server":
            source = "estimate"
        keep_tokens = max(200, system_tokens - overflow)
        trimmed = truncate_system_preserving_memory(system, keep_tokens)
        if trimmed != system:
            system = trimmed + "\n\n[System context truncated to fit the context window.]"
            trimmed_system = True
            used, source = measure_messages(pack(), base_url)

    packed = pack()
    if used > budget:
        compacted = compact_run_messages(
            packed,
            context_window,
            max_tokens,
            task_text=message_text(user_message),
            aggressive=True,
        )
        packed = compacted["messages"]
        used = compacted["used_tokens"]
        source = "estimate"

    return {
        "messages": packed,
        "system": system,
        "used_tokens": used,
        "budget_tokens": budget,
        "context_window": context_window,
        "reserved_output_tokens": reserved,
        "dropped_messages": len(dropped),
        "trimmed_system": trimmed_system,
        "summarized": summarized,
        "fits": used <= budget,
        "token_source": source,
    }
