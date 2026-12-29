"""Native desktop window helpers for Windows, macOS, and Linux."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from paths import data_root, frozen, resource_root

WINDOW_TITLE = "CodeChat"
WINDOW_WIDTH = 1280
WINDOW_HEIGHT = 840
WINDOW_MIN_SIZE = (960, 640)
WINDOW_BACKGROUND = "#FAFAFA"
LOCK_NAME = "codechat-window.lock"
APP_USER_MODEL_ID = "CodeChat.Desktop"

_mutex_handle = None
_lock_fd: Optional[int] = None
_icon_handles: list[int] = []


def env_flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def browser_fallback_allowed() -> bool:
    """Browser UI is a last resort when the native window cannot start."""
    return env_flag("CODECHAT_ALLOW_BROWSER")


def server_only_requested() -> bool:
    return env_flag("CODECHAT_SERVER_ONLY") or env_flag("CODECHAT_NO_WINDOW")


def window_icon_path() -> Optional[str]:
    root = resource_root() / "static"
    candidates = []
    if sys.platform == "win32":
        candidates.append(root / "codechat.ico")
    candidates.append(root / "codechat-icon.png")
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def apply_app_identity() -> None:
    """Give Windows a stable taskbar identity so the CodeChat icon is used."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def apply_windows_window_icon(hwnd: int, icon_path: Optional[str] = None) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    path = icon_path or window_icon_path()
    if not path or not Path(path).is_file():
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        image_icon = 1
        load_from_file = 0x0010
        wm_seticon = 0x0080
        icon_small = 0
        icon_big = 1
        big = user32.LoadImageW(None, path, image_icon, 32, 32, load_from_file)
        small = user32.LoadImageW(None, path, image_icon, 16, 16, load_from_file)
        if not big and not small:
            return False
        if big:
            user32.SendMessageW(hwnd, wm_seticon, icon_big, big)
            _icon_handles.append(int(big))
        if small:
            user32.SendMessageW(hwnd, wm_seticon, icon_small, small)
            _icon_handles.append(int(small))
        return True
    except Exception:
        return False


def watch_windows_window_icon(title: str = WINDOW_TITLE, timeout_sec: float = 12.0) -> None:
    if sys.platform != "win32":
        return
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            import ctypes

            hwnd = ctypes.windll.user32.FindWindowW(None, title)
            if hwnd and apply_windows_window_icon(int(hwnd)):
                return
        except Exception:
            return
        time.sleep(0.2)


def linux_prefers_qt() -> bool:
    if (os.environ.get("KDE_FULL_SESSION") or "").strip():
        return True
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    return "kde" in desktop or "plasma" in desktop


def backend_candidates(platform: Optional[str] = None) -> list[str]:
    forced = (os.getenv("PYWEBVIEW_GUI") or os.getenv("CODECHAT_WINDOW_GUI") or "").strip().lower()
    system = platform or sys.platform
    if forced:
        return [forced]
    if system == "win32":
        return ["edgechromium"]
    if system == "darwin":
        return ["cocoa"]
    if frozen() or linux_prefers_qt():
        return ["qt", "gtk"]
    return ["gtk", "qt"]


def window_backend(platform: Optional[str] = None) -> str:
    return backend_candidates(platform)[0]


def backend_importable(name: str) -> bool:
    modules = {
        "edgechromium": "webview.platforms.winforms",
        "cocoa": "webview.platforms.cocoa",
        "gtk": "webview.platforms.gtk",
        "qt": "webview.platforms.qt",
    }
    module_name = modules.get(name)
    if not module_name:
        return False
    try:
        __import__(module_name)
        return True
    except Exception:
        return False


def resolve_window_backend(platform: Optional[str] = None) -> str:
    """Pick the first native backend that can actually load on this machine."""
    errors = []
    for name in backend_candidates(platform):
        if backend_importable(name):
            return name
        errors.append(name)
    raise RuntimeError(
        native_window_missing_help(platform)
        + (f" Tried: {', '.join(errors)}." if errors else "")
    )


def native_window_missing_help(platform: Optional[str] = None) -> str:
    system = platform or sys.platform
    if system == "win32":
        return (
            "CodeChat needs the Microsoft Edge WebView2 Runtime to open its Windows program window. "
            "Install WebView2, then start CodeChat again."
        )
    if system == "darwin":
        return (
            "CodeChat needs the macOS Cocoa window support from pywebview. "
            "Reinstall with pip install -r requirements.txt, then start CodeChat again."
        )
    return (
        "CodeChat needs a Linux window toolkit. Install GTK 3 with WebKit2, or PyQt6 with QtWebEngine, "
        "then start CodeChat again."
    )


def lock_path() -> Path:
    return data_root() / LOCK_NAME


def mutex_name() -> str:
    digest = hashlib.sha256(str(data_root()).encode("utf-8")).hexdigest()[:16]
    return f"Local\\CodeChat.Desktop.Window.{digest}"


def acquire_window_lock() -> bool:
    """Return True when this process owns the single desktop window."""
    global _mutex_handle, _lock_fd
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.SetLastError(0)
        handle = kernel32.CreateMutexW(None, True, mutex_name())
        if not handle:
            return True
        already = ctypes.get_last_error() == 183
        if already:
            kernel32.CloseHandle(handle)
            return False
        _mutex_handle = handle
        return True

    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode("ascii"))
    _lock_fd = fd
    return True


def release_window_lock() -> None:
    global _mutex_handle, _lock_fd
    if os.name == "nt":
        if _mutex_handle:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(_mutex_handle)
            _mutex_handle = None
        return
    if _lock_fd is not None:
        try:
            import fcntl

            fcntl.flock(_lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(_lock_fd)
        except OSError:
            pass
        _lock_fd = None
        try:
            lock_path().unlink()
        except OSError:
            pass


def focus_existing_window(title: str = WINDOW_TITLE, timeout_sec: float = 4.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if _focus_once(title):
            return True
        time.sleep(0.2)
    return False


def _focus_once(title: str) -> bool:
    if os.name == "nt":
        return _focus_windows(title)
    if sys.platform == "darwin":
        return _focus_macos(title)
    return _focus_linux(title)


def _focus_windows(title: str) -> bool:
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _focus_macos(title: str) -> bool:
    script = (
        'tell application "System Events"\n'
        f'  set matches to (every process whose name is "{title}")\n'
        "  if matches is not {} then\n"
        "    set frontmost of item 1 of matches to true\n"
        "    return \"ok\"\n"
        "  end if\n"
        "end tell\n"
        'return "missing"'
    )
    try:
        completed = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0 and "ok" in (completed.stdout or "")


def _focus_linux(title: str) -> bool:
    commands = []
    if shutil.which("wmctrl"):
        commands.append(["wmctrl", "-a", title])
    if shutil.which("xdotool"):
        commands.append(["xdotool", "search", "--name", title, "windowactivate"])
    for command in commands:
        try:
            completed = subprocess.run(command, capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if completed.returncode == 0:
            return True
    return False


def reuse_running_window() -> bool:
    """If another CodeChat window owns the lock, bring it forward and return True."""
    if acquire_window_lock():
        return False
    focus_existing_window()
    return True
