"""Unified diffs, hunk selection, and search/replace patch application."""

from __future__ import annotations

import difflib
import re
from typing import Dict, List, Optional

HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def split_keep(text: str) -> List[str]:
    normalized = normalize_newlines(text)
    if normalized == "":
        return []
    parts = normalized.split("\n")
    if normalized.endswith("\n"):
        return [part + "\n" for part in parts[:-1]]
    return [part + "\n" for part in parts[:-1]] + [parts[-1]]


def make_unified_diff(path: str, original: str, proposed: str) -> str:
    diff = difflib.unified_diff(
        split_keep(original),
        split_keep(proposed),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
        lineterm="",
    )
    lines = []
    for line in diff:
        lines.append(line if line.endswith("\n") else line + "\n")
    return "".join(lines)


def parse_unified_diff(diff_text: str) -> List[Dict]:
    files: List[Dict] = []
    current: Optional[Dict] = None
    hunk: Optional[Dict] = None
    for raw in normalize_newlines(diff_text).split("\n"):
        if raw.startswith("--- "):
            if current:
                files.append(current)
            current = {"old_path": raw[4:].strip(), "new_path": "", "hunks": []}
            hunk = None
            continue
        if raw.startswith("+++ ") and current is not None:
            current["new_path"] = raw[4:].strip()
            continue
        header = HUNK_HEADER.match(raw)
        if header and current is not None:
            hunk = {
                "old_start": int(header.group(1)),
                "old_count": int(header.group(2) or "1"),
                "new_start": int(header.group(3)),
                "new_count": int(header.group(4) or "1"),
                "lines": [],
            }
            current["hunks"].append(hunk)
            continue
        if hunk is not None and raw[:1] in (" ", "+", "-", "\\"):
            hunk["lines"].append(raw)
    if current:
        files.append(current)
    return files


def hunks_from_texts(original: str, proposed: str) -> List[Dict]:
    parsed = parse_unified_diff(make_unified_diff("file", original, proposed))
    hunks = parsed[0]["hunks"] if parsed else []
    result = []
    for index, hunk in enumerate(hunks):
        result.append({
            "id": index,
            "old_start": hunk["old_start"],
            "old_count": hunk["old_count"],
            "new_start": hunk["new_start"],
            "new_count": hunk["new_count"],
            "lines": hunk["lines"],
            "header": f"@@ -{hunk['old_start']},{hunk['old_count']} +{hunk['new_start']},{hunk['new_count']} @@",
        })
    return result


def _hunk_sides(hunk: Dict) -> tuple[List[str], List[str]]:
    old_lines: List[str] = []
    new_lines: List[str] = []
    for line in hunk["lines"]:
        if line.startswith("\\"):
            continue
        text = line[1:]
        if line.startswith(" ") or line.startswith("-"):
            old_lines.append(text)
        if line.startswith(" ") or line.startswith("+"):
            new_lines.append(text)
    return old_lines, new_lines


def apply_hunks(original: str, hunks: List[Dict], selected_ids: Optional[List[int]] = None) -> str:
    selected = set(selected_ids) if selected_ids is not None else {hunk["id"] for hunk in hunks}
    source = [line[:-1] if line.endswith("\n") else line for line in split_keep(original)]
    output: List[str] = []
    cursor = 0

    for hunk in hunks:
        old_lines, new_lines = _hunk_sides(hunk)
        start = hunk["old_start"] - 1 if hunk["old_count"] else hunk["old_start"]
        start = max(0, min(start, len(source)))
        if start < cursor:
            start = cursor
        output.extend(source[cursor:start])
        cursor = start
        consume = len(old_lines) if old_lines or hunk["old_count"] == 0 else hunk["old_count"]
        if hunk["id"] in selected:
            output.extend(new_lines)
        else:
            output.extend(source[cursor:cursor + consume])
        cursor += consume

    output.extend(source[cursor:])
    if not output:
        return ""
    result = "\n".join(output)
    normalized = normalize_newlines(original)
    ends_with_nl = normalized.endswith("\n")
    if not normalized:
        no_newline = False
        for hunk in hunks:
            if hunk["id"] not in selected:
                continue
            saw_new_line = False
            for line in hunk["lines"]:
                if line.startswith("\\"):
                    if saw_new_line:
                        no_newline = True
                elif line[:1] in ("+", " "):
                    saw_new_line = True
                elif line.startswith("-"):
                    saw_new_line = False
        ends_with_nl = not no_newline
    if ends_with_nl and not result.endswith("\n"):
        result += "\n"
    return result


def apply_unified_diff(original: str, diff_text: str) -> str:
    parsed = parse_unified_diff(diff_text)
    if not parsed:
        raise ValueError("No unified diff hunks found")
    hunks = []
    for index, hunk in enumerate(parsed[0]["hunks"]):
        hunks.append({
            "id": index,
            "old_start": hunk["old_start"],
            "old_count": hunk["old_count"],
            "new_start": hunk["new_start"],
            "new_count": hunk["new_count"],
            "lines": hunk["lines"],
        })
    return apply_hunks(original, hunks)


def apply_search_replace(content: str, old: str, new: str, replace_all: bool = False) -> str:
    source = content or ""
    needle = old or ""
    if needle == "":
        raise ValueError("old_string is required")
    count = source.count(needle)
    if count == 0:
        raise ValueError("old_string was not found in the file")
    if count > 1 and not replace_all:
        raise ValueError(f"old_string matched {count} times; pass replace_all or use a unique string")
    if replace_all:
        return source.replace(needle, new)
    return source.replace(needle, new, 1)
