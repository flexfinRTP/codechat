"""Agent tool schemas and workspace-safe execution."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from media import classify_media
from patches import apply_search_replace, apply_unified_diff, make_unified_diff
from terminal import is_destructive, run_command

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
            "description": "Read a UTF-8 text file from the workspace, including pending proposed edits.",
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
            "description": "Replace the working checklist for this task. Mark a step done only after its files and code are complete.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tasks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "status": {"type": "string", "enum": ["pending", "done"]},
                            },
                            "required": ["title", "status"],
                        },
                    }
                },
                "required": ["tasks"],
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


def resolve_in_workspace(path: str, workspace: str) -> Path:
    if not workspace:
        raise ValueError("A workspace is required")
    raw = (path or ".").strip() or "."
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = Path(workspace) / raw
    resolved = candidate.resolve()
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
    ):
        self.workspace = workspace
        self.overlay = overlay
        self.stage_change = stage_change
        self.command_timeout_sec = command_timeout_sec
        self.approve_command = approve_command

    def current_text(self, path: Path) -> str:
        key = str(path)
        if key in self.overlay:
            return self.overlay[key]
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
        return ""

    def execute(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        handler = getattr(self, f"tool_{name}", None)
        if not handler:
            return {"ok": False, "error": f"Unknown tool: {name}"}
        try:
            return handler(arguments or {})
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def tool_list_dir(self, args: Dict[str, Any]) -> Dict[str, Any]:
        target = resolve_in_workspace(args.get("path") or ".", self.workspace)
        if not target.is_dir():
            return {"ok": False, "error": "Directory not found"}
        items = []
        for entry in sorted(target.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower())):
            if entry.name in IGNORE_DIRS:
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
            return {
                "ok": True,
                "path": str(target),
                "media_kind": media_kind,
                "content": f"{media_kind} file. The image or video bytes are sent to the model on the next turn when the server reports that input.",
            }
        text = self.current_text(target)
        lines = text.splitlines()
        start = int(args.get("start_line") or 1)
        end = int(args.get("end_line") or len(lines) or 1)
        start = max(1, start)
        end = min(len(lines), max(start, end))
        sliced = lines[start - 1:end]
        content = "\n".join(sliced)
        truncated = False
        if len(content) > 24000:
            content = content[:24000] + "\n[File slice truncated. Re-read with start_line/end_line for the rest.]"
            truncated = True
        return {
            "ok": True,
            "path": str(target),
            "start_line": start,
            "end_line": end,
            "total_lines": len(lines),
            "content": content,
            "truncated": truncated,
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
        files = [root] if root.is_file() else root.rglob("*")
        for file_path in files:
            if len(matches) >= max_results:
                break
            if not file_path.is_file():
                continue
            if any(part in IGNORE_DIRS for part in file_path.parts):
                continue
            if classify_media(str(file_path)):
                continue
            try:
                text = self.current_text(file_path)
            except OSError:
                continue
            for line_no, line in enumerate(text.splitlines(), start=1):
                hit = bool(pattern.search(line)) if pattern else query in line
                if hit:
                    matches.append({"path": str(file_path), "line": line_no, "text": line[:400]})
                    if len(matches) >= max_results:
                        break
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
        result = run_command(command, self.workspace, self.command_timeout_sec)
        result["ok"] = result["exit_code"] == 0
        return result


def parse_tool_arguments(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


TOOL_CALL_BLOCK = re.compile(r"<tool_call>\s*([\s\S]*?)\s*</tool_call>", re.IGNORECASE)
QWEN_TOOL = re.compile(r"✿FUNCTION✿:\s*(\w+)\s*✿ARGS✿:\s*([\s\S]*?)(?=✿FUNCTION✿|$)", re.IGNORECASE)


def strip_tool_markup(text: str) -> str:
    cleaned = TOOL_CALL_BLOCK.sub("", text or "")
    cleaned = QWEN_TOOL.sub("", cleaned)
    return cleaned.strip()


def parse_text_tool_calls(text: str) -> List[Dict[str, Any]]:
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
            calls.append({"id": f"text-{len(calls)+1}", "name": name, "arguments": parse_tool_arguments(arguments)})
    for match in QWEN_TOOL.finditer(text or ""):
        calls.append({
            "id": f"qwen-{len(calls)+1}",
            "name": match.group(1),
            "arguments": parse_tool_arguments(match.group(2).strip()),
        })
    return calls
