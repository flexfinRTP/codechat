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


def _under_test() -> bool:
    """True when this process is a unit test, pytest, or eval run."""
    flag = (os.getenv("CODECHAT_TESTING") or "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return True
    if os.getenv("PYTEST_CURRENT_TEST"):
        return True
    if "pytest" in sys.modules or "unittest" in sys.modules:
        return True
    argv = [str(item) for item in sys.argv if item]
    if not argv:
        return False
    argv0 = Path(argv[0])
    name = argv0.name.lower()
    if name in {"pytest", "pytest.exe", "py.test", "py.test.exe"}:
        return True
    parts = [part.lower() for part in argv0.parts]
    if name == "__main__.py" and ("unittest" in parts or "pytest" in parts):
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name in {"harness_eval.py", "offline_eval.py"}:
        return True
    return False


def isolate_test_data() -> Path:
    """Create the throwaway data root used by tests, evals, and pytest."""
    global _TEST_DATA
    os.environ["CODECHAT_TESTING"] = "1"
    if _TEST_DATA is None:
        import tempfile

        _TEST_DATA = Path(tempfile.mkdtemp(prefix="codechat-test-"))
    return _TEST_DATA


def data_root() -> Path:
    if not frozen() and _under_test():
        return isolate_test_data()
    override = (os.getenv("CODECHAT_DATA") or "").strip()
    if override:
        root = Path(override).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        return root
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
        from urllib.parse import unquote, urlparse

        parsed = urlparse(text)
        host = unquote(parsed.netloc or "").strip()
        if host and host.lower() not in {"localhost", "127.0.0.1"}:
            return True
        return False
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


def normalize_user_path(raw: str) -> str:
    """Turn a typed, pasted, or stored path into a local filesystem path."""
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        return ""
    if text.lower().startswith("file:"):
        from urllib.parse import unquote, urlparse

        parsed = urlparse(text)
        path = unquote(parsed.path or "")
        if os.name == "nt" and path.startswith("/") and len(path) > 2 and path[2] == ":":
            path = path[1:]
        if parsed.netloc and parsed.netloc.lower() not in {"", "localhost", "127.0.0.1"}:
            path = f"//{parsed.netloc}{path}"
        text = path or text
    text = os.path.expandvars(os.path.expanduser(text))
    if os.name == "nt":
        text = text.replace("/", "\\")
        if len(text) == 2 and text[1] == ":":
            text += "\\"
    return text


def browse_roots() -> list[dict]:
    """Starting places for the folder picker on Windows, macOS, and Linux."""
    roots: list[dict] = []
    seen: set[str] = set()

    def add(path: Path, label: str) -> None:
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            return
        if not resolved.is_dir():
            return
        key = str(resolved)
        if key in seen:
            return
        seen.add(key)
        roots.append({"path": key, "label": label})

    home = Path.home()
    add(home, "Home")
    add(home / "Desktop", "Desktop")
    add(home / "Documents", "Documents")
    add(home / "Downloads", "Downloads")
    if os.name == "nt":
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = Path(f"{letter}:\\")
            if is_network_path(str(drive)):
                continue
            if drive.exists():
                add(drive, f"{letter}:")
    else:
        add(Path("/"), "/")
        volumes = Path("/Volumes")
        if volumes.is_dir():
            try:
                for entry in sorted(volumes.iterdir(), key=lambda item: item.name.lower()):
                    if entry.is_dir():
                        add(entry, entry.name)
            except OSError:
                pass
        media = Path("/media")
        if media.is_dir():
            try:
                for entry in sorted(media.iterdir(), key=lambda item: item.name.lower()):
                    if entry.is_dir():
                        add(entry, entry.name)
            except OSError:
                pass
    return roots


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
