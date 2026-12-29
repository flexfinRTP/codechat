"""Agent tool schemas and workspace-safe execution."""

from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from harness_guard import arguments_are_broken, coerce_tool_arguments
from media import classify_media
from patches import apply_search_replace, apply_unified_diff, make_unified_diff
from paths import reject_network_path
from registry import ToolSpec
from security import is_protected_data_path
from terminal import is_destructive, run_command

READ_ONLY_BUILTINS = frozenset({"list_dir", "read_file", "search"})
READ_FILE_MAX_BYTES = 2_000_000
SEARCH_FILE_MAX_BYTES = 1_000_000
READ_SLICE_CHARS = 24000

IGNORE_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".env",
    "env", ".idea", ".vscode", ".cursor", "dist", "build", ".next",
}

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and folders in a workspace directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative or absolute directory path. Defaults to workspace root."}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file from the workspace, including pending proposed edits. Image and video files return a text note only; this model does not receive pixels.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Search workspace text files for a string or regular expression.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "path": {"type": "string"},
                    "regex": {"type": "boolean"},
                    "max_results": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Propose a full-file write. The change stays pending until the user accepts the diff.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "append_file",
            "description": "Propose adding text to the end of a file. Use for large files: write_file the first part, then append_file the rest in chunks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apply_patch",
            "description": "Propose a patch using a unified diff or a unique search/replace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "diff": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                    "replace_all": {"type": "boolean"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_plan",
            "description": "Create or update the working task list for this chat. Keep one step in_progress. Mark a step done only after its files and code are complete. Set merge to false to replace the whole list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "merge": {"type": "boolean", "description": "Merge into the current list. Defaults to true."},
                    "tasks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "title": {"type": "string"},
                                "status": {"type": "string", "enum": ["pending", "in_progress", "done", "cancelled"]},
                            },
                            "required": ["title", "status"],
                        },
                    },
                    "todos": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "title": {"type": "string"},
                                "status": {"type": "string", "enum": ["pending", "in_progress", "done", "cancelled"]},
                            },
                            "required": ["title", "status"],
                        },
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command in the workspace. Destructive commands require user approval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                },
                "required": ["command"],
            },
        },
    },
]


def tool_schemas(vision_enabled: bool = False, video_enabled: bool = False) -> List[Dict[str, Any]]:
    schemas = copy.deepcopy(TOOL_SCHEMAS)
    if vision_enabled and video_enabled:
        detail = "read_file also views image and video files: the tool result is text, then the pixels are sent as tool output."
    elif vision_enabled:
        detail = "read_file also views image files: the tool result is text, then the pixels are sent as tool output. Video files stay a text note."
    elif video_enabled:
        detail = "read_file also views video files: the tool result is text, then the frames are sent as tool output. Image files stay a text note."
    else:
        detail = "read_file on an image or video returns a text note only; this model does not receive pixels."
    for schema in schemas:
        function = schema.get("function") or {}
        if function.get("name") == "read_file":
            function["description"] = (
                "Read a UTF-8 text file from the workspace, including pending proposed edits. " + detail
            )
    return schemas


def resolve_in_workspace(path: str, workspace: str) -> Path:
    if not workspace:
        raise ValueError("A workspace is required")
    raw = (path or ".").strip() or "."
    reject_network_path(raw)
    reject_network_path(workspace)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = Path(workspace) / raw
    resolved = candidate.resolve()
    reject_network_path(str(resolved))
    if is_protected_data_path(resolved):
        raise PermissionError("Refusing to access CodeChat data files")
    root = Path(workspace).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("Path is outside the workspace") from exc
    return resolved


class ToolRuntime:
    def __init__(
        self,
        workspace: Optional[str],
        overlay: Dict[str, str],
        stage_change: Callable[[str, str, str], Dict],
        command_timeout_sec: int,
        approve_command: Callable[[str], bool],
        cancel: Optional[threading.Event] = None,
        *,
        private: bool = False,
        extra_network_patterns: Optional[List[str]] = None,
        on_privacy_warning: Optional[Callable[[str], None]] = None,
        registry=None,
        policy=None,
        plan_mode: bool = False,
        conversation_id: Optional[int] = None,
        record_private_path: Optional[Callable[[str], None]] = None,
        vision_enabled: bool = False,
        video_enabled: bool = False,
    ):
        self.workspace = workspace
        self.overlay = overlay
        self.stage_change = stage_change
        self.command_timeout_sec = command_timeout_sec
        self.approve_command = approve_command
        self.cancel = cancel
        self.live_output = {"stdout": "", "stderr": ""}
        self.private = bool(private)
        self.extra_network_patterns = list(extra_network_patterns or [])
        self.on_privacy_warning = on_privacy_warning
        self.privacy_warning_sent = False
        self.registry = registry
        self.policy = policy
        self.plan_mode = bool(plan_mode)
        self.conversation_id = conversation_id
        self.record_private_path = record_private_path
        self.vision_enabled = bool(vision_enabled)
        self.video_enabled = bool(video_enabled)
        self.touched_paths: List[str] = []

    def current_text(self, path: Path) -> str:
        key = str(path)
        if key in self.overlay:
            return self.overlay[key]
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
        return ""

    def _iter_workspace_files(self, root: Path):
        if root.is_file():
            yield root
            return
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in IGNORE_DIRS and not name.startswith(".")]
            for name in filenames:
                if name.lower().endswith(("-shm", "-wal", "-journal")):
                    continue
                yield Path(dirpath) / name

    def _read_line_slice(self, path: Path, start: int, end: Optional[int]) -> Dict[str, Any]:
        key = str(path)
        if key in self.overlay:
            lines = self.overlay[key].splitlines()
            total = len(lines)
            start = max(1, start)
            stop = total if end is None else min(total, max(start, end))
            sliced = lines[start - 1:stop]
            content = "\n".join(sliced)
            truncated = False
            if len(content) > READ_SLICE_CHARS:
                content = content[:READ_SLICE_CHARS] + "\n[File slice truncated. Re-read with start_line/end_line for the rest.]"
                truncated = True
            return {
                "content": content,
                "start_line": start,
                "end_line": stop,
                "total_lines": total,
                "truncated": truncated,
            }
        start = max(1, start)
        selected: List[str] = []
        total = 0
        bytes_read = 0
        truncated = False
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line_no, line in enumerate(handle, start=1):
                total = line_no
                bytes_read += len(line.encode("utf-8", errors="replace"))
                if line_no < start:
                    continue
                if end is not None and line_no > end:
                    continue
                if truncated:
                    continue
                if bytes_read > READ_FILE_MAX_BYTES and not selected:
                    truncated = True
                    continue
                selected.append(line.rstrip("\n"))
                if sum(len(item) + 1 for item in selected) > READ_SLICE_CHARS:
                    truncated = True
        stop = start + len(selected) - 1 if selected else start
        if end is not None:
            stop = min(stop, max(start, end))
        content = "\n".join(selected)
        if truncated and "[File slice truncated" not in content:
            content = content[:READ_SLICE_CHARS] + "\n[File slice truncated. Re-read with start_line/end_line for the rest.]"
        return {
            "content": content,
            "start_line": start,
            "end_line": stop if selected else start,
            "total_lines": total,
            "truncated": truncated,
        }

    def execute(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if self.registry is not None and self.policy is not None:
            try:
                spec = self.registry.get(name, self.policy, plan_mode=self.plan_mode)
            except Exception as exc:
                return {"ok": False, "error": str(exc), "refused": True}
            try:
                result = spec.handler(arguments or {})
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            self._note_paths(name, arguments or {}, result)
            return result if isinstance(result, dict) else {"ok": True, "result": result}
        return self.execute_builtin(name, arguments)

    def execute_builtin(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        handler = getattr(self, f"tool_{name}", None)
        if not handler:
            return {"ok": False, "error": f"Unknown tool: {name}"}
        try:
            result = handler(arguments or {})
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        self._note_paths(name, arguments or {}, result)
        return result

    def _note_paths(self, name: str, arguments: Dict[str, Any], result: Any) -> None:
        path = None
        if isinstance(result, dict):
            path = result.get("path")
        if not path:
            path = arguments.get("path")
        if path:
            text = str(path)
            if text not in self.touched_paths:
                self.touched_paths.append(text)
            if self.private and self.record_private_path:
                try:
                    self.record_private_path(text)
                except Exception:
                    pass

    def tool_list_dir(self, args: Dict[str, Any]) -> Dict[str, Any]:
        target = resolve_in_workspace(args.get("path") or ".", self.workspace)
        if not target.is_dir():
            return {"ok": False, "error": "Directory not found"}
        items = []
        for entry in sorted(target.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower())):
            if entry.name in IGNORE_DIRS or entry.name.lower().endswith(("-shm", "-wal", "-journal")):
                continue
            items.append({
                "name": entry.name,
                "path": str(entry),
                "is_dir": entry.is_dir(),
                "size": entry.stat().st_size if entry.is_file() else None,
            })
        return {"ok": True, "path": str(target), "items": items}

    def tool_read_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = args.get("path")
        if not path:
            return {"ok": False, "error": "path is required"}
        target = resolve_in_workspace(path, self.workspace)
        if not target.is_file() and str(target) not in self.overlay:
            return {"ok": False, "error": "File not found"}
        media_kind = classify_media(str(target))
        if media_kind in ("image", "video", "audio", "pdf") and str(target) not in self.overlay:
            if media_kind == "image" and self.vision_enabled:
                content = "image file. Pixels are sent as tool output after this result."
            elif media_kind == "video" and self.video_enabled:
                content = "video file. Frames are sent as tool output after this result."
            elif media_kind in ("image", "video"):
                content = f"{media_kind} file. The loaded model does not receive {media_kind} pixels; use the file path."
            else:
                content = f"{media_kind} file. Use the file path."
            return {
                "ok": True,
                "path": str(target),
                "media_kind": media_kind,
                "content": content,
            }
        start = int(args.get("start_line") or 1)
        end_raw = args.get("end_line")
        end = int(end_raw) if end_raw not in (None, "") else None
        sliced = self._read_line_slice(target, start, end)
        return {
            "ok": True,
            "path": str(target),
            "start_line": sliced["start_line"],
            "end_line": sliced["end_line"],
            "total_lines": sliced["total_lines"],
            "content": sliced["content"],
            "truncated": sliced["truncated"],
        }

    def tool_search(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = args.get("query") or ""
        if not query:
            return {"ok": False, "error": "query is required"}
        root = resolve_in_workspace(args.get("path") or ".", self.workspace)
        use_regex = bool(args.get("regex"))
        max_results = int(args.get("max_results") or 50)
        pattern = re.compile(query) if use_regex else None
        matches = []
        for file_path in self._iter_workspace_files(root):
            if len(matches) >= max_results:
                break
            if self.cancel is not None and self.cancel.is_set():
                return {"ok": False, "error": "Search stopped", "matches": matches}
            if not file_path.is_file() and str(file_path) not in self.overlay:
                continue
            if classify_media(str(file_path)):
                continue
            try:
                if str(file_path) in self.overlay:
                    line_iter = enumerate(self.overlay[str(file_path)].splitlines(), start=1)
                    for line_no, line in line_iter:
                        hit = bool(pattern.search(line)) if pattern else query in line
                        if hit:
                            matches.append({"path": str(file_path), "line": line_no, "text": line[:400]})
                            if len(matches) >= max_results:
                                break
                    continue
                if file_path.stat().st_size > SEARCH_FILE_MAX_BYTES:
                    continue
                with file_path.open("r", encoding="utf-8", errors="replace") as handle:
                    for line_no, line in enumerate(handle, start=1):
                        text = line.rstrip("\n")
                        hit = bool(pattern.search(text)) if pattern else query in text
                        if hit:
                            matches.append({"path": str(file_path), "line": line_no, "text": text[:400]})
                            if len(matches) >= max_results:
                                break
            except OSError:
                continue
        return {"ok": True, "query": query, "matches": matches}

    def tool_write_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = args.get("path")
        if not path:
            return {"ok": False, "error": "path is required"}
        target = resolve_in_workspace(path, self.workspace)
        proposed = args.get("content")
        if proposed is None:
            return {"ok": False, "error": "content is required"}
        original = self.current_text(target) if target.exists() or str(target) in self.overlay else ""
        change = self.stage_change(str(target), original if target.exists() or str(target) in self.overlay else "", proposed)
        self.overlay[str(target)] = proposed
        return {"ok": True, "pending": True, "change": change}

    def tool_append_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = args.get("path")
        if not path:
            return {"ok": False, "error": "path is required"}
        if args.get("content") is None:
            return {"ok": False, "error": "content is required"}
        target = resolve_in_workspace(path, self.workspace)
        original = self.current_text(target)
        proposed = original + args["content"]
        change = self.stage_change(str(target), original, proposed)
        self.overlay[str(target)] = proposed
        return {"ok": True, "pending": True, "total_lines": len(proposed.splitlines()), "change": change}

    def tool_apply_patch(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = args.get("path")
        if not path:
            return {"ok": False, "error": "path is required"}
        target = resolve_in_workspace(path, self.workspace)
        original = self.current_text(target)
        if args.get("diff"):
            proposed = apply_unified_diff(original, args["diff"])
        elif args.get("old_string") is not None:
            proposed = apply_search_replace(
                original,
                args.get("old_string") or "",
                args.get("new_string") or "",
                bool(args.get("replace_all")),
            )
        else:
            return {"ok": False, "error": "Provide diff or old_string/new_string"}
        change = self.stage_change(str(target), original, proposed)
        self.overlay[str(target)] = proposed
        return {"ok": True, "pending": True, "change": change}

    def tool_run_command(self, args: Dict[str, Any]) -> Dict[str, Any]:
        command = args.get("command") or ""
        if is_destructive(command):
            approved = self.approve_command(command)
            if not approved:
                return {"ok": False, "error": "Command rejected by user", "command": command}
        def show(stdout: str, stderr: str) -> None:
            self.live_output = {"stdout": stdout[-4000:], "stderr": stderr[-4000:]}

        self.live_output = {"stdout": "", "stderr": ""}
        def warn(message: str) -> None:
            if self.privacy_warning_sent:
                return
            self.privacy_warning_sent = True
            if self.on_privacy_warning:
                self.on_privacy_warning(message)

        result = run_command(
            command,
            self.workspace,
            self.command_timeout_sec,
            self.cancel,
            show,
            private=self.private,
            extra_network_patterns=self.extra_network_patterns,
            on_privacy_warning=warn if self.private else None,
        )
        result["ok"] = result.get("exit_code") == 0 and not result.get("refused")
        return result


def parse_tool_arguments(raw: Any, tool_name: str = "") -> Dict[str, Any]:
    return coerce_tool_arguments(raw, tool_name)


TOOL_CALL_BLOCK = re.compile(r"<tool_call>\s*([\s\S]*?)\s*</tool_call>", re.IGNORECASE)
QWEN_TOOL = re.compile(r"✿FUNCTION✿:\s*(\w+)\s*✿ARGS✿:\s*([\s\S]*?)(?=✿FUNCTION✿|$)", re.IGNORECASE)


def strip_tool_markup(text: str) -> str:
    cleaned = TOOL_CALL_BLOCK.sub("", text or "")
    cleaned = QWEN_TOOL.sub("", cleaned)
    return cleaned.strip()


def parse_text_tool_calls(text: str, allowed_names: Optional[Any] = None) -> List[Dict[str, Any]]:
    allowed = None
    if allowed_names is not None:
        allowed = {str(name) for name in allowed_names}
    calls = []
    for match in TOOL_CALL_BLOCK.finditer(text or ""):
        payload = match.group(1).strip()
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            continue
        name = data.get("name") or data.get("function")
        arguments = data.get("arguments") or data.get("parameters") or {}
        if name:
            calls.append({
                "id": f"text-{len(calls)+1}",
                "name": name,
                "arguments": parse_tool_arguments(arguments, name),
                "broken": arguments_are_broken(arguments, name),
            })
    for match in QWEN_TOOL.finditer(text or ""):
        raw_args = match.group(2).strip()
        calls.append({
            "id": f"qwen-{len(calls)+1}",
            "name": match.group(1),
            "arguments": parse_tool_arguments(raw_args, match.group(1)),
            "broken": arguments_are_broken(raw_args, match.group(1)),
        })
    if allowed is None:
        return calls
    kept = []
    for call in calls:
        if call["name"] in allowed:
            kept.append(call)
        else:
            kept.append({
                **call,
                "refused": True,
                "error": f"Tool {call['name']!r} is not available in this run",
            })
    return kept


def builtin_tool_specs(runtime: ToolRuntime, vision_enabled: bool = False, video_enabled: bool = False) -> List[ToolSpec]:
    specs = []
    for schema in tool_schemas(vision_enabled, video_enabled):
        function = schema.get("function") or {}
        name = function.get("name")
        if not name:
            continue
        specs.append(
            ToolSpec(
                name=name,
                description=function.get("description") or name,
                parameters=function.get("parameters") or {"type": "object", "properties": {}},
                handler=lambda arguments, tool_name=name: runtime.execute_builtin(tool_name, arguments or {}),
                source="builtin",
                read_only=name in READ_ONLY_BUILTINS,
                network=False,
            )
        )
    return specs


def schema_token_count(schemas: List[Dict[str, Any]]) -> int:
    from tokens import estimate_tokens

    return estimate_tokens(json.dumps(schemas or [], ensure_ascii=False))


def apply_schema_budget(
    schemas: List[Dict[str, Any]],
    budget_tokens: int,
) -> tuple[List[Dict[str, Any]], List[str]]:
    """Keep schemas within budget. Excess MCP tools are deferred first."""
    kept = list(schemas or [])
    deferred: List[str] = []
    if budget_tokens <= 0:
        return kept, deferred
    while kept and schema_token_count(kept) > budget_tokens:
        drop_at = None
        for index in range(len(kept) - 1, -1, -1):
            name = ((kept[index].get("function") or {}).get("name") or "")
            if str(name).startswith("mcp__"):
                drop_at = index
                break
        if drop_at is None:
            break
        dropped = kept.pop(drop_at)
        deferred.append(((dropped.get("function") or {}).get("name") or "mcp"))
    deferred.reverse()
    return kept, deferred
