"""Fit system prompt, history, and live tool traces into the model window."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from tokens import count_tokens, estimate_tokens, message_text

MEMORY_MARK = "\n\nCACHED RUN MEMORY:\n"
KEEP_RECENT_TOOLS = 4
KEEP_TAIL_MESSAGES = 8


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
        total += count + 4
        if part_source != "server":
            source = "estimate"
    return total, source


def estimate_messages(messages: List[dict], extra_tokens: int = 0) -> int:
    total = extra_tokens
    for message in messages:
        total += estimate_tokens(message_blob(message)) + 4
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


def set_message_text(message: Dict[str, Any], text: str) -> Dict[str, Any]:
    updated = dict(message)
    content = updated.get("content", "")
    if isinstance(content, list):
        updated["content"] = [{"type": "text", "text": text}]
    else:
        updated["content"] = text
    return updated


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


def _task_index(messages: List[dict], task_text: str) -> Optional[int]:
    if not task_text:
        return None
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") != "user":
            continue
        if message_text(messages[index]) == task_text:
            return index
    return None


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

    for index, message in enumerate(working):
        role = str(message.get("role") or "")
        if role == "system":
            continue
        text = message_blob(message)
        limit = cap if role != "tool" else max(120, cap // 2)
        if estimate_tokens(text) > limit:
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

    task_index = _task_index(working, task_text)
    start = 1 if working and working[0].get("role") == "system" else 0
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
        working.pop(drop_at)
        if task_index is not None and drop_at < task_index:
            task_index -= 1

    if used() > budget:
        for index, message in enumerate(working):
            if message.get("role") == "tool":
                working[index] = set_message_text(
                    message,
                    truncate_text(message_text(message), 60 if aggressive else 100, keep_tail=False),
                )
            if used() <= budget:
                break

    if used() > budget and working and working[0].get("role") == "system":
        system = str(working[0].get("content") or "")
        working[0] = set_message_text(
            working[0],
            truncate_text(system, max(400, budget // 3), keep_tail=False),
        )

    used_tokens = used()
    return {
        "messages": working,
        "used_tokens": used_tokens,
        "budget_tokens": budget,
        "context_window": context_window,
        "reserved_output_tokens": reserved,
        "fits": used_tokens <= budget,
        "compacted": True,
        "token_source": "estimate",
    }


def fit_context(
    system_prompt: str,
    history: List[dict],
    user_message: dict,
    context_window: int,
    max_tokens: int,
    base_url: str,
) -> Dict[str, Any]:
    reserved = max(256, min(max_tokens, context_window // 2))
    budget = max(512, context_window - reserved)
    working_history = list(history)
    dropped = 0
    system = system_prompt
    source = "server"

    def pack() -> List[dict]:
        return [{"role": "system", "content": system}] + working_history + [user_message]

    used, source = measure_messages(pack(), base_url)
    while used > budget and working_history:
        working_history.pop(0)
        dropped += 1
        used, source = measure_messages(pack(), base_url)

    trimmed_system = False
    if used > budget:
        overflow = used - budget
        system_tokens, sys_source = _count(system, base_url)
        if sys_source != "server":
            source = "estimate"
        keep_chars = max(500, int(len(system) * max(system_tokens - overflow, 200) / max(system_tokens, 1)))
        if keep_chars < len(system):
            system = system[:keep_chars] + "\n\n[System context truncated to fit the context window.]"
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
        "dropped_messages": dropped,
        "trimmed_system": trimmed_system,
        "fits": used <= budget,
        "token_source": source,
    }
