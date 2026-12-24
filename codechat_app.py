"""Portable CodeChat desktop app. Opens its own program window."""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

from paths import data_root, resolve_llm_root


ROOT = data_root()
os.chdir(ROOT)
os.environ.setdefault("LLM_ROOT", str(resolve_llm_root()))

from app import app  # noqa: E402


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def http_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2.0) as response:
            return 200 <= int(response.status) < 500
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False


def show_error(message: str) -> None:
    log_path = ROOT / "codechat-error.log"
    try:
        log_path.write_text(message, encoding="utf-8")
    except OSError:
        pass
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, "CodeChat", 0x10)
            return
        except Exception:
            pass
    if sys.platform == "darwin":
        try:
            import subprocess
            subprocess.run(
                ["osascript", "-e", f'display alert "CodeChat" message {json_quote(message)}'],
                check=False,
            )
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def json_quote(message: str) -> str:
    return '"' + message.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def window_backend() -> str:
    if sys.platform == "win32":
        return "edgechromium"
    if sys.platform == "darwin":
        return "cocoa"
    return "gtk"


def ensure_local_model() -> None:
    if os.getenv("CODECHAT_SKIP_MODEL") == "1":
        return
    if port_open(8080) and http_ok("http://127.0.0.1:8080/v1/models"):
        return
    try:
        from runtime_control import read_runtime, start_llama_server, wait_for_ready

        runtime = read_runtime()
        start_llama_server(runtime["context_window"], runtime["model_id"])
        wait_for_ready("http://127.0.0.1:8080/v1", runtime["context_window"], runtime["model_id"])
    except Exception as exc:
        show_error(f"CodeChat is open, but the local model did not start:\n{exc}")


def start_server(host: str, port: int) -> None:
    app.run(host=host, port=port, debug=False, threaded=True, use_reloader=False)


def wait_for_ui(url: str, timeout_sec: float = 20.0) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if http_ok(url):
            return
        time.sleep(0.2)
    raise TimeoutError("CodeChat window could not reach the local app.")


def main() -> None:
    host = os.getenv("CODECHAT_HOST", "127.0.0.1")
    port = int(os.getenv("CODECHAT_PORT") or os.getenv("PORT") or "5000")
    url = f"http://{host}:{port}"
    try:
        if not (port_open(port) and http_ok(url)):
            server = threading.Thread(target=start_server, args=(host, port), daemon=True)
            server.start()
            wait_for_ui(url)
        threading.Thread(target=ensure_local_model, daemon=True).start()
        if os.getenv("CODECHAT_NO_WINDOW") == "1":
            while True:
                time.sleep(1)
        import webview

        webview.create_window(
            "CodeChat",
            url,
            width=1280,
            height=840,
            min_size=(960, 640),
        )
        webview.start(gui=window_backend())
    except Exception:
        show_error(traceback.format_exc())
        raise SystemExit(1)


if __name__ == "__main__":
    main()
