"""Start llama-server and CodeChat on this PC, then open the native program window."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


from paths import data_root, resolve_llm_root

APP_ROOT = data_root()
if os.name == "nt":
    PYTHON = APP_ROOT / "venv" / "Scripts" / "python.exe"
else:
    PYTHON = APP_ROOT / "venv" / "bin" / "python"
PACKAGED_EXE = APP_ROOT / ("CodeChat.exe" if os.name == "nt" else "CodeChat")
LLM_ROOT = resolve_llm_root()
START_MODEL = LLM_ROOT / ("start-model.ps1" if os.name == "nt" else "start-model.sh")
LOG_DIR = LLM_ROOT / "logs"
CREATE_NO_WINDOW = 0x08000000


def app_port() -> int:
    return int(os.getenv("CODECHAT_PORT") or os.getenv("PORT") or "5000")


def codechat_url() -> str:
    return f"http://127.0.0.1:{app_port()}"


def model_port() -> int:
    from runtime_control import llama_port

    return llama_port()


def model_base_url() -> str:
    from runtime_control import local_base_url

    return local_base_url()


def model_url() -> str:
    return model_base_url().rstrip("/") + "/models"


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
    if port_open(model_port()) and http_ok(model_url()):
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "llama-server-launch.log"
    log_handle = open(log_path, "a", encoding="utf-8")
    env = os.environ.copy()
    env.setdefault("LLM_ROOT", str(LLM_ROOT))
    if START_MODEL.is_file() and os.name == "nt":
        command = [
            "powershell",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(START_MODEL),
        ]
        cwd = str(START_MODEL.parent)
    elif START_MODEL.is_file():
        command = ["bash", str(START_MODEL)]
        cwd = str(START_MODEL.parent)
    else:
        python = PYTHON if PYTHON.is_file() else Path(sys.executable)
        command = [
            str(python),
            "-c",
            (
                "from runtime_control import local_base_url, read_runtime, start_llama_server, wait_for_ready; "
                "runtime = read_runtime(); "
                "start_llama_server(runtime['context_window'], runtime['model_id']); "
                "wait_for_ready(local_base_url(), runtime['context_window'], runtime['model_id'])"
            ),
        ]
        cwd = str(APP_ROOT)
    subprocess.Popen(
        command,
        cwd=cwd,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        env=env,
        creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    wait_for(lambda: port_open(model_port()) and http_ok(model_url()), 240, "llama-server")


def desktop_command() -> list[str]:
    if PACKAGED_EXE.is_file() and getattr(sys, "frozen", False) is False and not PYTHON.is_file():
        return [str(PACKAGED_EXE)]
    python = PYTHON if PYTHON.is_file() else Path(sys.executable)
    return [str(python), str(APP_ROOT / "codechat_app.py")]


def start_codechat() -> None:
    """Start the native window process when this launcher is not already that process."""
    if port_open(app_port()) and http_ok(codechat_url()):
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "codechat.log"
    log_handle = open(log_path, "a", encoding="utf-8")
    env = os.environ.copy()
    env["CODECHAT_DEBUG"] = "0"
    env["CODECHAT_HOST"] = "127.0.0.1"
    env.setdefault("LLM_ROOT", str(LLM_ROOT))
    command = desktop_command()
    subprocess.Popen(
        command,
        cwd=str(APP_ROOT),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        env=env,
        creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    wait_for(lambda: port_open(app_port()) and http_ok(codechat_url()), 60, "CodeChat")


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
        from codechat_app import main as desktop_main

        desktop_main()
        return 0
    except Exception as exc:
        show_error(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
