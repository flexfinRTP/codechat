"""Start llama-server and CodeChat on this PC, then open the local UI."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path


from paths import data_root, resolve_llm_root

APP_ROOT = data_root()
PYTHON = APP_ROOT / "venv" / "Scripts" / "python.exe"
PACKAGED_EXE = APP_ROOT / ("CodeChat.exe" if os.name == "nt" else "CodeChat")
LLM_ROOT = resolve_llm_root()
START_MODEL = LLM_ROOT / ("start-model.ps1" if os.name == "nt" else "start-model.sh")
LOG_DIR = LLM_ROOT / "logs"
CODECHAT_URL = "http://127.0.0.1:5000"
MODEL_URL = "http://127.0.0.1:8080/v1/models"
CREATE_NO_WINDOW = 0x08000000


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def http_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return 200 <= int(response.status) < 500
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False


def wait_for(check, timeout_sec: int, label: str) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if check():
            return
        time.sleep(0.5)
    raise TimeoutError(f"{label} did not become ready")


def start_model() -> None:
    if port_open(8080) and http_ok(MODEL_URL):
        return
    if not START_MODEL.is_file():
        raise FileNotFoundError(f"Model start script not found: {START_MODEL}")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "llama-server-launch.log"
    log_handle = open(log_path, "a", encoding="utf-8")
    subprocess.Popen(
        [
            "powershell",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(START_MODEL),
        ],
        cwd=str(START_MODEL.parent),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        creationflags=CREATE_NO_WINDOW,
    )
    wait_for(lambda: port_open(8080) and http_ok(MODEL_URL), 240, "llama-server")


def start_codechat() -> None:
    if port_open(5000) and http_ok(CODECHAT_URL):
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "codechat.log"
    log_handle = open(log_path, "a", encoding="utf-8")
    env = os.environ.copy()
    env["CODECHAT_DEBUG"] = "0"
    env["CODECHAT_HOST"] = "127.0.0.1"
    env.setdefault("LLM_ROOT", str(LLM_ROOT))
    if PACKAGED_EXE.is_file() and getattr(sys, "frozen", False) is False and not PYTHON.is_file():
        command = [str(PACKAGED_EXE)]
    elif PYTHON.is_file():
        command = [str(PYTHON), "app.py"]
    elif PACKAGED_EXE.is_file():
        command = [str(PACKAGED_EXE)]
    else:
        raise FileNotFoundError("CodeChat executable or venv Python was not found")
    subprocess.Popen(
        command,
        cwd=str(APP_ROOT),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        env=env,
        creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    wait_for(lambda: port_open(5000) and http_ok(CODECHAT_URL), 60, "CodeChat")


def show_error(message: str) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, "CodeChat", 0x10)
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def main() -> int:
    try:
        start_model()
        start_codechat()
        webbrowser.open(CODECHAT_URL)
        return 0
    except Exception as exc:
        show_error(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
