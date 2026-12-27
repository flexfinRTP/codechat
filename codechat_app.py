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

from paths import data_root, frozen, resolve_llm_root, resource_root


ROOT = data_root()
os.chdir(ROOT)
os.environ.setdefault("LLM_ROOT", str(resolve_llm_root()))

# Chromium / WebView2 switches. Set before importing webview so the loader
# appends them through WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS.
# Names verified against Chromium command-line switches and WebView2 docs:
# --disable-background-networking, --disable-component-update,
# --disable-domain-reliability, --disable-sync, --metrics-recording-only,
# --no-pings, --disable-breakpad, --disable-features=msSmartScreenProtection.
WEBVIEW2_PRIVACY_ARGS = " ".join(
    [
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-domain-reliability",
        "--disable-sync",
        "--disable-breakpad",
        "--metrics-recording-only",
        "--no-pings",
        "--disable-features=msSmartScreenProtection,OptimizationHints,"
        "AutofillServerCommunication,MediaRouter,Translate",
    ]
)

LOCAL_ONLY_MARKER = "local_only.marker"


def apply_webview2_browser_args() -> str:
    """Best-effort WebView2/Chromium privacy args. Does not sandbox the runtime."""
    if sys.platform != "win32":
        return ""
    existing = (os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS") or "").strip()
    merged = WEBVIEW2_PRIVACY_ARGS if not existing else f"{existing} {WEBVIEW2_PRIVACY_ARGS}"
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = merged
    return merged


def local_only_requested(argv: list[str] | None = None) -> bool:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--local-only" in args:
        return True
    if (os.getenv("CODECHAT_LOCAL_ONLY") or "").strip() in {"1", "true", "True"}:
        return True
    marker_roots = [resource_root(), data_root()]
    return any((root / LOCAL_ONLY_MARKER).is_file() for root in marker_roots)


def honor_install_profile(argv: list[str] | None = None) -> None:
    """Write local-only install.json on first frozen/start when a marker or flag is present.

    load_install_profile reads <data_root()>/install.json, including frozen builds
    where data_root() is the folder next to the executable.
    """
    from policy import load_install_profile, write_install_profile

    if local_only_requested(argv):
        write_install_profile(True)
        return
    profile = load_install_profile()
    if frozen() and not os.path.isfile(profile.path):
        # Missing file means connected-capable; leave it unless a marker/flag asked otherwise.
        return


from app import app  # noqa: E402
from security import require_loopback_bind  # noqa: E402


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
    return "qt"


def webview_storage_path() -> str:
    path = ROOT / "webview-private"
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def ensure_local_model() -> None:
    if os.getenv("CODECHAT_SKIP_MODEL") == "1":
        return
    from runtime_control import llama_port, local_base_url, read_runtime, start_llama_server, wait_for_ready

    base = local_base_url()
    if port_open(llama_port()) and http_ok(base.rstrip("/") + "/models"):
        return
    try:
        runtime = read_runtime()
        start_llama_server(runtime["context_window"], runtime["model_id"])
        wait_for_ready(base, runtime["context_window"], runtime["model_id"])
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
    honor_install_profile()
    apply_webview2_browser_args()
    try:
        host = require_loopback_bind(os.getenv("CODECHAT_HOST", "127.0.0.1"))
    except ValueError as exc:
        show_error(str(exc))
        raise SystemExit(1)
    port = int(os.getenv("CODECHAT_PORT") or os.getenv("PORT") or "5000")
    url = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    try:
        if not (port_open(port) and http_ok(url)):
            server = threading.Thread(target=start_server, args=(host, port), daemon=True)
            server.start()
            wait_for_ui(url)
        threading.Thread(target=ensure_local_model, daemon=True).start()
        if os.getenv("CODECHAT_NO_WINDOW") == "1":
            while True:
                time.sleep(1)
        apply_webview2_browser_args()
        import webview

        # pywebview default: target=_blank / NewWindowRequested opens the OS browser.
        # That browser is outside CodeChat. Loading the URL in this window would
        # replace the app UI, so the default stays in place.
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

        webview.create_window(
            "CodeChat",
            url,
            width=1280,
            height=840,
            min_size=(960, 640),
        )
        webview.start(
            gui=window_backend(),
            private_mode=True,
            storage_path=webview_storage_path(),
        )
    except Exception:
        show_error(traceback.format_exc())
        raise SystemExit(1)


if __name__ == "__main__":
    main()
