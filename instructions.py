"""Load workspace AGENTS.md / CLAUDE.md instruction files."""

from __future__ import annotations

import os
from pathlib import Path

INSTRUCTION_NAMES = ("AGENTS.md", "CLAUDE.md")
DEFAULT_MAX_CHARS = 8000


def load_instructions(workspace: str | os.PathLike[str], max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Return root AGENTS.md, or CLAUDE.md when AGENTS.md is absent."""
    root = _workspace_root(workspace)
    if root is None:
        return ""
    text = _read_instruction_file(root, root)
    return _clip(text, max_chars)


def nested_for_path(
    workspace: str | os.PathLike[str],
    path: str | os.PathLike[str],
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Collect instruction files from workspace root down to path.

    Farther files come first; nearer files are last and win when the budget
    truncates from the start.
    """
    root = _workspace_root(workspace)
    if root is None:
        return ""
    target = _confine(root, path)
    if target is None:
        return ""
    directory = target if target.is_dir() else target.parent
    chain: list[Path] = []
    current = directory
    while True:
        chain.append(current)
        if current == root:
            break
        parent = current.parent
        if parent == current:
            return ""
        current = parent
        try:
            current.relative_to(root)
        except ValueError:
            return ""
    chain.reverse()
    parts: list[str] = []
    for folder in chain:
        text = _read_instruction_file(root, folder)
        if not text:
            continue
        relative = folder.relative_to(root).as_posix()
        label = "workspace root" if relative == "." else relative
        parts.append(f"# Instructions from {label}\n{text}")
    combined = "\n\n".join(parts)
    return _clip_keep_end(combined, max_chars)


def _workspace_root(workspace: str | os.PathLike[str]) -> Path | None:
    try:
        root = Path(workspace).resolve()
    except OSError:
        return None
    if not root.is_dir():
        return None
    return root


def _confine(root: Path, path: str | os.PathLike[str]) -> Path | None:
    raw = Path(path)
    candidate = raw if raw.is_absolute() else (root / raw)
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    return resolved


def _read_instruction_file(root: Path, folder: Path) -> str:
    try:
        folder_resolved = folder.resolve()
        folder_resolved.relative_to(root)
    except (OSError, ValueError):
        return ""
    for name in INSTRUCTION_NAMES:
        candidate = folder_resolved / name
        if not candidate.is_file():
            continue
        if not _file_inside(root, candidate):
            continue
        try:
            return candidate.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return ""
    return ""


def _file_inside(root: Path, path: Path) -> bool:
    try:
        resolved = path.resolve()
        resolved.relative_to(root)
        return resolved.is_file()
    except (OSError, ValueError):
        return False


def _clip(text: str, max_chars: int) -> str:
    if max_chars <= 0 or not text:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars == 1:
        return "…"
    return text[: max_chars - 1] + "…"


def _clip_keep_end(text: str, max_chars: int) -> str:
    if max_chars <= 0 or not text:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars == 1:
        return "…"
    return "…" + text[-(max_chars - 1) :]
