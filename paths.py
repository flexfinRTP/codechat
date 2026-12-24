"""Resolve bundled resources, writable app data, and the local model folder."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_root() -> Path:
    if frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def data_root() -> Path:
    if frozen():
        exe = Path(sys.executable).resolve()
        if sys.platform == "darwin" and ".app/Contents/MacOS" in exe.as_posix():
            root = Path.home() / "Library" / "Application Support" / "CodeChat"
            root.mkdir(parents=True, exist_ok=True)
            return root
        return exe.parent
    return Path(__file__).resolve().parent


def resolve_llm_root() -> Path:
    raw = (os.getenv("LLM_ROOT") or "").strip()
    if raw and raw != "LLM_ROOT":
        return Path(raw)
    candidates = [data_root() / "llm"]
    if os.name == "nt":
        candidates.append(Path(r"D:\llm"))
    candidates.append(Path.home() / "llm")
    for path in candidates:
        if path.is_dir():
            return path
    return candidates[0]
