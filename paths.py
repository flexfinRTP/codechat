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


_TEST_DATA: Path | None = None


def data_root() -> Path:
    override = (os.getenv("CODECHAT_DATA") or "").strip()
    if override:
        root = Path(override).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        return root
    if not frozen() and "unittest" in sys.modules:
        global _TEST_DATA
        if _TEST_DATA is None:
            import tempfile

            _TEST_DATA = Path(tempfile.mkdtemp(prefix="codechat-unittest-"))
        return _TEST_DATA
    if frozen():
        exe = Path(sys.executable).resolve()
        if sys.platform == "darwin" and ".app/Contents/MacOS" in exe.as_posix():
            root = Path.home() / "Library" / "Application Support" / "CodeChat"
            root.mkdir(parents=True, exist_ok=True)
            return root
        return exe.parent
    return Path(__file__).resolve().parent


def is_network_path(raw: str) -> bool:
    """True for UNC paths, file:// hosts, and Windows mapped network drives."""
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        return False
    lowered = text.replace("/", "\\")
    if lowered.startswith("\\\\") or text.startswith("//"):
        return True
    if lowered.lower().startswith("\\\\?\\unc\\"):
        return True
    if text.lower().startswith("file:"):
        rest = text[5:].lstrip("/\\")
        if rest.startswith("\\\\") or (rest and rest[0] not in "/\\" and ":" not in rest[:3]):
            host = rest.split("/", 1)[0].split("\\", 1)[0]
            if host and host.lower() not in {"", "localhost", "127.0.0.1"}:
                return True
    if os.name == "nt":
        drive = Path(text).drive
        if drive and len(drive) >= 2 and drive[1] == ":":
            try:
                import ctypes
                kind = int(ctypes.windll.kernel32.GetDriveTypeW(drive + "\\"))
                return kind == 4
            except Exception:
                return False
    return False


def reject_network_path(raw: str) -> None:
    if is_network_path(raw):
        raise PermissionError("Network paths are not allowed")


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
