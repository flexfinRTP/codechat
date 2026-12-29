"""Guards that keep long runs alive: stall watchdog, loop detection, stitching, safe tool output."""

from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

FIRST_TOKEN_TIMEOUT = float(os.getenv("LLM_FIRST_TOKEN_TIMEOUT", "300"))
STREAM_IDLE_TIMEOUT = float(os.getenv("LLM_STREAM_IDLE_TIMEOUT", "180"))
HEARTBEAT_SECONDS = 5.0
PREFILL_HEARTBEAT_SECONDS = 2.0
LOOP_WARN = 3
LOOP_STOP = 5

HEARTBEAT = object()

TRUNCATED_CALL_ERROR = (
    "Tool arguments were cut off or were not valid JSON, so nothing ran. Send the whole call again. "
    "For a large file, write_file only the first 150 lines, then add the rest with append_file in chunks."
)
TRUNCATED_PLAN_ERROR = (
    "update_plan arguments were cut off or were not valid JSON, so the task list was not changed. "
    "Send a short update_plan call with a few brief step titles. Do not paste the whole user request into one title."
)
RESUME_MID_OUTPUT = (
    "The output limit cut you off. Resume at the exact next character. No apology, no recap, "
    "do not repeat finished lines, and do not reopen the code fence."
)


class StreamStalled(RuntimeError):
    pass


def watch_stream(
    factory: Callable[[], Any],
    cancel: threading.Event,
    first_timeout: Optional[float] = None,
    idle_timeout: Optional[float] = None,
    heartbeat: float = HEARTBEAT_SECONDS,
    prefill_heartbeat: Optional[float] = None,
) -> Iterator[Any]:
    """Yield stream chunks, plus HEARTBEAT while quiet. Stops on cancel; raises on stall."""
    first_timeout = FIRST_TOKEN_TIMEOUT if first_timeout is None else first_timeout
    idle_timeout = STREAM_IDLE_TIMEOUT if idle_timeout is None else idle_timeout
    first_beat = heartbeat if prefill_heartbeat is None else prefill_heartbeat
    inbox: "queue.Queue[Tuple[str, Any]]" = queue.Queue(maxsize=256)
    closed = threading.Event()
    holder: Dict[str, Any] = {}

    def put(item: Tuple[str, Any]) -> None:
        while not closed.is_set():
            try:
                inbox.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    def pump() -> None:
        try:
            holder["stream"] = factory()
            for chunk in holder["stream"]:
                if closed.is_set():
                    break
                put(("chunk", chunk))
            put(("end", None))
        except BaseException as exc:  # handed to the consumer thread
            put(("error", exc))

    threading.Thread(target=pump, daemon=True).start()
    last = beat = time.monotonic()
    limit = first_timeout
    got_token = False
    first_prefill_pending = prefill_heartbeat is not None
    try:
        while not cancel.is_set():
            interval = heartbeat if got_token else first_beat
            if first_prefill_pending and not got_token:
                first_prefill_pending = False
                beat = time.monotonic()
                yield HEARTBEAT
                continue
            try:
                kind, value = inbox.get(timeout=min(0.25, interval))
            except queue.Empty:
                now = time.monotonic()
                if now - last > limit:
                    raise StreamStalled(f"The model sent nothing for {int(limit)} seconds")
                if now - beat >= interval:
                    beat = now
                    yield HEARTBEAT
                continue
            if kind == "end":
                return
            if kind == "error":
                raise value
            last = beat = time.monotonic()
            limit = idle_timeout
            got_token = True
            yield value
    finally:
        closed.set()
        close = getattr(holder.get("stream"), "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


def _strip_json_fences(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _load_json_value(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        pass
    trimmed = re.sub(r",\s*([}\]])", r"\1", text)
    if trimmed != text:
        try:
            return json.loads(trimmed)
        except (TypeError, ValueError):
            pass
    return None


def _extract_json_object(text: str) -> Optional[str]:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    return text[start:end + 1]


def _close_truncated_json(text: str) -> Optional[str]:
    raw = (text or "").strip()
    if not raw.startswith("{"):
        extracted = _extract_json_object(raw)
        raw = extracted or raw
    if not raw.startswith("{"):
        return None
    stack: List[str] = []
    in_string = False
    escape = False
    for char in raw:
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]" and stack and stack[-1] == char:
            stack.pop()
    if in_string:
        raw += '"'
    raw = re.sub(r",\s*$", "", raw)
    while stack:
        raw += stack.pop()
    return raw


def coerce_tool_arguments_ex(raw: Any, tool_name: str = "") -> tuple[Dict[str, Any], bool]:
    """Parse tool arguments, repairing common local-model JSON mistakes."""
    if isinstance(raw, dict):
        return raw, True
    if not raw:
        return {}, True
    text = _strip_json_fences(raw if isinstance(raw, str) else str(raw))
    parsed = _load_json_value(text)
    if isinstance(parsed, str):
        parsed = _load_json_value(_strip_json_fences(parsed))
    if isinstance(parsed, dict):
        return parsed, True
    extracted = _extract_json_object(text)
    if extracted:
        parsed = _load_json_value(extracted)
        if isinstance(parsed, dict):
            return parsed, True
    if tool_name == "update_plan":
        closed = _close_truncated_json(text)
        if closed:
            parsed = _load_json_value(closed)
            if isinstance(parsed, dict) and (parsed.get("tasks") or parsed.get("todos") or parsed.get("plan")):
                return parsed, True
    return {}, False


def coerce_tool_arguments(raw: Any, tool_name: str = "") -> Dict[str, Any]:
    parsed, _ok = coerce_tool_arguments_ex(raw, tool_name)
    return parsed


def arguments_are_broken(raw: Any, tool_name: str = "") -> bool:
    _parsed, ok = coerce_tool_arguments_ex(raw, tool_name)
    return not ok


def truncated_call_error(tool_name: str = "") -> str:
    if tool_name == "update_plan":
        return TRUNCATED_PLAN_ERROR
    return TRUNCATED_CALL_ERROR


class LoopDetector:
    """Count identical call + identical outcome pairs."""

    def __init__(self) -> None:
        self.seen: Dict[str, int] = {}

    def record(self, name: str, arguments: Any, result: Any) -> int:
        outcome = {k: v for k, v in result.items() if k != "change"} if isinstance(result, dict) else result
        key = json.dumps([name, arguments, outcome], sort_keys=True, default=str)
        self.seen[key] = self.seen.get(key, 0) + 1
        return self.seen[key]


def tool_result_limit(context_window: int) -> int:
    """Characters of one tool result kept in the live window (about 1/8 of it)."""
    return max(800, min(context_window // 8, 4000)) * 3


def encode_tool_result(result: Any, limit: int) -> str:
    """Serialize a tool result within the limit while staying valid JSON."""
    text = json.dumps(result, default=str)
    if len(text) <= limit or not isinstance(result, dict):
        return text[:limit]
    trimmed = dict(result)
    trimmed["truncated"] = True
    budget = limit
    for _ in range(8):
        for key, value in result.items():
            if isinstance(value, str) and len(value) > budget // 2:
                if key == "content":
                    kept = value[: budget // 2]
                    if "\n" in kept:
                        kept = kept.rsplit("\n", 1)[0]
                        trimmed["next_start_line"] = int(result.get("start_line") or 1) + kept.count("\n") + 1
                else:
                    half = budget // 4
                    kept = value[:half] + "\n[...]\n" + value[-half:]
                trimmed[key] = kept
            elif isinstance(value, list):
                trimmed[key] = value[: max(1, budget // 250)]
        text = json.dumps(trimmed, default=str)
        if len(text) <= limit:
            return text
        budget //= 2
    return json.dumps({"ok": result.get("ok", True), "truncated": True, "path": result.get("path")})


def has_open_fence(text: str) -> bool:
    return len(re.findall(r"^[ \t]*```", text or "", re.MULTILINE)) % 2 == 1


def stitch(previous: str, addition: str) -> str:
    """Join a cut reply to its continuation without breaking the code in the middle."""
    if has_open_fence(previous):
        addition = re.sub(r"\A\s*```[^\n]*\n", "", addition, count=1)
    for size in range(min(len(previous), len(addition), 400), 19, -1):
        if previous.endswith(addition[:size]):
            return previous + addition[size:]
    return previous + addition


def clip_block(text: str, limit: int, hint: str) -> str:
    """Keep the start of a prompt block and say how to get the rest."""
    value = str(text or "")
    if len(value) <= limit:
        return value
    return f"{value[:limit]}\n[{len(value) - limit} more characters; {hint}]"


def newest_within(items: List[dict], limit: int) -> List[dict]:
    """Newest artifacts that fit the character budget, one per distinct content, oldest first."""
    kept: List[dict] = []
    seen = set()
    used = 0
    for item in reversed(items or []):
        content = item.get("content") or ""
        if content in seen or used + len(content) > limit:
            continue
        seen.add(content)
        used += len(content)
        kept.append(item)
    return kept[::-1]


RECAP_PROMPT = (
    "Update the running summary of a coding chat so work can continue without the old messages. "
    "Reply with only these headings, terse bullets, under 250 words: "
    "Goal / Constraints from the user / Done / Files / Decisions / Open next steps. "
    "Keep exact file paths, names and numbers. Do not invent anything."
)


def recap_request(prior: str, turns: List[dict]) -> List[dict]:
    lines = [f"Previous summary:\n{prior}"] if prior else []
    for message in turns:
        content = message.get("content")
        if isinstance(content, list):
            content = " ".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        lines.append(f"{str(message.get('role') or '').upper()}: {str(content or '')[:700]}")
        metadata = message.get("metadata") or {}
        for item in (metadata.get("tool_trace") or [])[-8:]:
            arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
            target = arguments.get("path") or arguments.get("command") or ""
            lines.append(f"  tool {item.get('name')} {str(target)[:120]}")
    body = "\n".join(lines)
    return [{"role": "system", "content": RECAP_PROMPT}, {"role": "user", "content": body[-9000:]}]


def last_work_digest(messages: List[dict], limit: int = 10) -> str:
    """Short record of the previous turn's tool work, which plain chat history drops."""
    for message in reversed(messages or []):
        if message.get("role") != "assistant":
            continue
        metadata = message.get("metadata") or {}
        lines = []
        for item in (metadata.get("tool_trace") or [])[-limit:]:
            name = item.get("name")
            if name == "update_plan":
                continue
            result = item.get("result") if isinstance(item.get("result"), dict) else {}
            args = item.get("arguments") or {}
            target = args.get("path") or args.get("command") or args.get("query") or result.get("path") or ""
            status = "ok" if result.get("ok", True) else f"failed: {str(result.get('error'))[:80]}"
            pending = " (pending user approval)" if result.get("pending") else ""
            snippet = ""
            if name in {"read_file", "search"} and result.get("ok", True):
                snippet = str(result.get("content") or "")
                if not snippet and result.get("matches"):
                    snippet = "; ".join(
                        f"{match.get('path')}:{match.get('line')}" for match in (result.get("matches") or [])[:6]
                    )
            elif name == "run_command":
                snippet = str(result.get("stdout") or result.get("stderr") or result.get("output") or "")
            snippet = re.sub(r"\s+", " ", snippet).strip()[:180]
            line = f"- {name} {str(target)[:120]}: {status}{pending}"
            if snippet:
                line += f" | {snippet}"
            lines.append(line)
        if not lines:
            return ""
        digest = "Tool work from your previous turn (snippets below; re-read only if you need the rest):\n" + "\n".join(lines)
        return digest[:2000]
