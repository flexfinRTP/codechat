"""Native folder and file pickers for Windows, macOS, and Linux."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

_dialog_lock = threading.Lock()


def native_picker_available() -> bool:
    if os.getenv("CODECHAT_NO_NATIVE_PICKER", "").strip() in {"1", "true", "True"}:
        return False
    if "unittest" in sys.modules:
        return False
    if os.name == "nt":
        return True
    if sys.platform == "darwin":
        return bool(shutil.which("osascript"))
    return bool(shutil.which("zenity") or shutil.which("kdialog") or shutil.which("python3"))


def pick_folder(title: str = "Select Workspace Folder", initial: Optional[str] = None) -> Optional[str]:
    """Return a selected directory, empty string if cancelled, or None if unavailable."""
    if not native_picker_available():
        return None
    with _dialog_lock:
        if os.name == "nt":
            return _windows_pick_folder(title, initial)
        if sys.platform == "darwin":
            return _mac_pick_folder(title, initial)
        return _linux_pick_folder(title, initial)


def pick_files(title: str = "Attach files", initial: Optional[str] = None) -> Optional[list[str]]:
    """Return selected files, empty list if cancelled, or None if unavailable."""
    if not native_picker_available():
        return None
    with _dialog_lock:
        if os.name == "nt":
            return _windows_pick_files(title, initial)
        if sys.platform == "darwin":
            return _mac_pick_files(title, initial)
        return _linux_pick_files(title, initial)


def _run(command: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _clean_lines(raw: str) -> list[str]:
    lines = []
    for line in (raw or "").replace("\r\n", "\n").split("\n"):
        text = line.strip().strip('"')
        if text:
            lines.append(text)
    return lines


def _windows_pick_folder(title: str, initial: Optional[str] = None) -> Optional[str]:
    chosen = _windows_explorer_dialog(title, initial=initial, folders=True, multiple=False)
    if chosen is None:
        return None
    if not chosen:
        return ""
    path = chosen[0]
    return path if Path(path).is_dir() else ""


def _windows_pick_files(title: str, initial: Optional[str] = None) -> Optional[list[str]]:
    chosen = _windows_explorer_dialog(title, initial=initial, folders=False, multiple=True)
    if chosen is None:
        return None
    return [path for path in chosen if Path(path).is_file()]


def _windows_dialog_owner():
    """Return the CodeChat window handle so native dialogs stay in front of it."""
    try:
        import ctypes
        from ctypes.wintypes import DWORD, HWND
    except Exception:
        return None
    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.FindWindowW.restype = HWND
    hwnd = user32.FindWindowW(None, "CodeChat")
    if hwnd:
        return hwnd
    user32.GetForegroundWindow.restype = HWND
    foreground = user32.GetForegroundWindow()
    if not foreground:
        return None
    pid = DWORD()
    user32.GetWindowThreadProcessId(foreground, ctypes.byref(pid))
    if pid.value == os.getpid():
        return foreground
    return None


def _bring_windows_dialog_forward(title: str, owner, stop: threading.Event) -> None:
    """Keep the native dialog above the app window while it is open."""
    try:
        import ctypes
        from ctypes.wintypes import HWND
    except Exception:
        return
    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.FindWindowW.restype = HWND
    hwnd_topmost = -1
    swp_nosize = 0x0001
    swp_nomove = 0x0002
    swp_showwindow = 0x0040
    gw_owner = 4

    def find_dialog():
        hwnd = user32.FindWindowW(None, title)
        if hwnd and hwnd != owner:
            return hwnd
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, HWND, ctypes.c_void_p)
        def callback(candidate, _lparam):
            if not user32.IsWindowVisible(candidate):
                return True
            if owner and user32.GetWindow(candidate, gw_owner) == owner:
                found.append(candidate)
                return False
            return True

        user32.EnumWindows(callback, 0)
        return found[0] if found else None

    while not stop.wait(0.05):
        hwnd = find_dialog()
        if not hwnd:
            continue
        user32.ShowWindow(hwnd, 5)
        user32.SetWindowPos(
            hwnd,
            hwnd_topmost,
            0,
            0,
            0,
            0,
            swp_nosize | swp_nomove | swp_showwindow,
        )
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        while not stop.wait(0.2):
            if not user32.IsWindow(hwnd):
                return
            user32.SetWindowPos(
                hwnd,
                hwnd_topmost,
                0,
                0,
                0,
                0,
                swp_nosize | swp_nomove | swp_showwindow,
            )
        return


def _windows_explorer_dialog(
    title: str,
    initial: Optional[str] = None,
    folders: bool = False,
    multiple: bool = False,
) -> Optional[list[str]]:
    """Show the Vista/Windows Explorer common item dialog."""
    try:
        import ctypes
        from ctypes import HRESULT, POINTER, byref, c_void_p, c_ulong, c_wchar_p
        from ctypes.wintypes import DWORD, HWND
    except Exception:
        return None

    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx.argtypes = [c_void_p, DWORD]
    ole32.CoInitializeEx.restype = HRESULT
    ole32.CoCreateInstance.argtypes = [
        c_void_p, c_void_p, DWORD, c_void_p, POINTER(c_void_p)
    ]
    ole32.CoCreateInstance.restype = HRESULT
    ole32.CoTaskMemFree.argtypes = [c_void_p]
    shell32 = ctypes.windll.shell32
    shell32.SHCreateItemFromParsingName.argtypes = [
        c_wchar_p, c_void_p, c_void_p, POINTER(c_void_p)
    ]
    shell32.SHCreateItemFromParsingName.restype = HRESULT

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        def __init__(self, text: str):
            import uuid

            value = uuid.UUID(text)
            super().__init__(
                value.time_low,
                value.time_mid,
                value.time_hi_version,
                (ctypes.c_ubyte * 8).from_buffer_copy(value.bytes[8:]),
            )

    def com_method(ptr, index, restype, *argtypes):
        vtbl = ctypes.cast(ptr, POINTER(c_void_p))[0]
        func = ctypes.cast(vtbl, POINTER(c_void_p))[index]
        proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
        return proto(func)

    def release(ptr):
        if ptr:
            com_method(ptr, 2, c_ulong)(ptr)

    CLSID_FileOpenDialog = GUID("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")
    IID_IFileOpenDialog = GUID("d57c7288-d4ad-4768-be02-9d969532d960")
    IID_IShellItem = GUID("43826d1e-e718-42ee-bc55-a1e261c37bfe")
    FOS_PICKFOLDERS = 0x20
    FOS_FORCEFILESYSTEM = 0x40
    FOS_ALLOWMULTISELECT = 0x200
    FOS_PATHMUSTEXIST = 0x800
    FOS_FILEMUSTEXIST = 0x1000
    SIGDN_FILESYSPATH = 0x80058000
    CLSCTX_INPROC_SERVER = 1
    ERROR_CANCELLED = 0x800704C7

    ole32.CoInitializeEx(None, 2)
    dialog = c_void_p()
    hr = ole32.CoCreateInstance(
        byref(CLSID_FileOpenDialog),
        None,
        CLSCTX_INPROC_SERVER,
        byref(IID_IFileOpenDialog),
        byref(dialog),
    )
    if hr or not dialog:
        return None
    try:
        options = DWORD()
        com_method(dialog, 10, HRESULT, POINTER(DWORD))(dialog, byref(options))
        flags = options.value | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST
        if folders:
            flags |= FOS_PICKFOLDERS
        else:
            flags |= FOS_FILEMUSTEXIST
            if multiple:
                flags |= FOS_ALLOWMULTISELECT
        com_method(dialog, 9, HRESULT, DWORD)(dialog, flags)
        com_method(dialog, 17, HRESULT, c_wchar_p)(dialog, title)
        if initial and Path(initial).is_dir():
            item = c_void_p()
            if shell32.SHCreateItemFromParsingName(
                str(Path(initial)), None, byref(IID_IShellItem), byref(item)
            ) == 0 and item:
                com_method(dialog, 12, HRESULT, c_void_p)(dialog, item)
                release(item)
        owner = _windows_dialog_owner()
        user32 = ctypes.windll.user32
        try:
            user32.AllowSetForegroundWindow(-1)
        except Exception:
            pass
        stop_raise = threading.Event()
        raiser = threading.Thread(
            target=_bring_windows_dialog_forward,
            args=(title, owner, stop_raise),
            daemon=True,
        )
        raiser.start()
        try:
            hr = com_method(dialog, 3, HRESULT, HWND)(dialog, owner or None)
        finally:
            stop_raise.set()
        if hr:
            if (int(hr) & 0xFFFFFFFF) == ERROR_CANCELLED:
                return []
            return None
        paths: list[str] = []
        if folders or not multiple:
            result = c_void_p()
            if com_method(dialog, 20, HRESULT, POINTER(c_void_p))(dialog, byref(result)) or not result:
                return []
            name = c_wchar_p()
            if com_method(result, 5, HRESULT, ctypes.c_int, POINTER(c_wchar_p))(
                result, SIGDN_FILESYSPATH, byref(name)
            ) == 0 and name.value:
                paths.append(name.value)
                ole32.CoTaskMemFree(name)
            release(result)
        else:
            items = c_void_p()
            if com_method(dialog, 27, HRESULT, POINTER(c_void_p))(dialog, byref(items)) or not items:
                return []
            count = DWORD()
            com_method(items, 7, HRESULT, POINTER(DWORD))(items, byref(count))
            for index in range(count.value):
                item = c_void_p()
                if com_method(items, 8, HRESULT, DWORD, POINTER(c_void_p))(items, index, byref(item)) or not item:
                    continue
                name = c_wchar_p()
                if com_method(item, 5, HRESULT, ctypes.c_int, POINTER(c_wchar_p))(
                    item, SIGDN_FILESYSPATH, byref(name)
                ) == 0 and name.value:
                    paths.append(name.value)
                    ole32.CoTaskMemFree(name)
                release(item)
            release(items)
        return paths
    except Exception:
        return None
    finally:
        release(dialog)


def _mac_pick_folder(title: str, initial: Optional[str] = None) -> Optional[str]:
    prompt = title.replace('"', '\\"')
    location = ""
    if initial and Path(initial).is_dir():
        location = f' default location POSIX file "{str(Path(initial)).replace(chr(34), "")}"'
    script = f'POSIX path of (choose folder with prompt "{prompt}"{location})'
    try:
        completed = _run(["osascript", "-e", script])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        err = (completed.stderr or "").lower()
        if "cancel" in err or completed.returncode == 1:
            return ""
        return None
    lines = _clean_lines(completed.stdout)
    if not lines:
        return ""
    path = lines[-1].rstrip("/")
    return path if Path(path).is_dir() else ""


def _mac_pick_files(title: str, initial: Optional[str] = None) -> Optional[list[str]]:
    prompt = title.replace('"', '\\"')
    location = ""
    if initial and Path(initial).is_dir():
        location = f' default location POSIX file "{str(Path(initial)).replace(chr(34), "")}"'
    script = (
        f'set chosen to choose file with prompt "{prompt}"{location} with multiple selections allowed\n'
        'set out to ""\n'
        "repeat with f in chosen\n"
        "set out to out & POSIX path of f & linefeed\n"
        "end repeat\n"
        "return out"
    )
    try:
        completed = _run(["osascript", "-e", script])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        err = (completed.stderr or "").lower()
        if "cancel" in err or completed.returncode == 1:
            return []
        return None
    return [path for path in _clean_lines(completed.stdout) if Path(path).is_file()]


def _linux_pick_folder(title: str, initial: Optional[str] = None) -> Optional[str]:
    start = initial if initial and Path(initial).is_dir() else str(Path.home())
    if shutil.which("zenity"):
        command = ["zenity", "--file-selection", "--directory", f"--title={title}", f"--filename={start}/"]
    elif shutil.which("kdialog"):
        command = ["kdialog", "--getexistingdirectory", start, "--title", title]
    else:
        return _tk_pick_folder(title, start)
    try:
        completed = _run(command)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return ""
    lines = _clean_lines(completed.stdout)
    if not lines:
        return ""
    path = lines[-1]
    return path if Path(path).is_dir() else ""


def _linux_pick_files(title: str, initial: Optional[str] = None) -> Optional[list[str]]:
    start = initial if initial and Path(initial).is_dir() else str(Path.home())
    if shutil.which("zenity"):
        command = ["zenity", "--file-selection", "--multiple", "--separator=\n", f"--title={title}", f"--filename={start}/"]
    elif shutil.which("kdialog"):
        command = ["kdialog", "--getopenfilename", start, "--multiple", "--separate-output", "--title", title]
    else:
        return _tk_pick_files(title, start)
    try:
        completed = _run(command)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return []
    return [path for path in _clean_lines(completed.stdout) if Path(path).is_file()]


def _tk_pick_folder(title: str, initial: Optional[str] = None) -> Optional[str]:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception:
        return None
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    path = filedialog.askdirectory(title=title, initialdir=initial or None) or ""
    root.destroy()
    return path


def _tk_pick_files(title: str, initial: Optional[str] = None) -> Optional[list[str]]:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception:
        return None
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    paths = filedialog.askopenfilenames(title=title, initialdir=initial or None) or ()
    root.destroy()
    return [str(path) for path in paths]
