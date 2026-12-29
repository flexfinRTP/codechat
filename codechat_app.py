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
import webbrowser

from desktop import (
    WINDOW_BACKGROUND,
    WINDOW_HEIGHT,
    WINDOW_MIN_SIZE,
    WINDOW_TITLE,
    WINDOW_WIDTH,
    apply_app_identity,
    browser_fallback_allowed,
    native_window_missing_help,
    release_window_lock,
    resolve_window_backend,
    reuse_running_window,
    server_only_requested,
    watch_windows_window_icon,
    window_backend,
    window_icon_path,
)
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


from app import app, prepare_runtime  # noqa: E402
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
    prepare_runtime()
    app.run(host=host, port=port, debug=False, threaded=True, use_reloader=False)


def wait_for_ui(url: str, timeout_sec: float = 20.0) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if http_ok(url):
            return
        time.sleep(0.2)
    raise TimeoutError("CodeChat window could not reach the local app.")


def ui_url(host: str, port: int) -> str:
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def keep_server_alive() -> None:
    while True:
        time.sleep(1)


def open_browser_fallback(url: str) -> None:
    webbrowser.open(url)
    keep_server_alive()


def start_native_window(url: str) -> None:
    apply_app_identity()
    apply_webview2_browser_args()
    import webview

    # pywebview default: target=_blank / NewWindowRequested opens the OS browser.
    # That browser is outside CodeChat. Loading the URL in this window would
    # replace the app UI, so the default stays in place.
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    icon = window_icon_path()
    webview.create_window(
        WINDOW_TITLE,
        url,
        width=WINDOW_WIDTH,
        height=WINDOW_HEIGHT,
        min_size=WINDOW_MIN_SIZE,
        background_color=WINDOW_BACKGROUND,
        text_select=True,
    )
    threading.Thread(target=watch_windows_window_icon, daemon=True).start()
    webview.start(
        gui=resolve_window_backend(),
        private_mode=True,
        storage_path=webview_storage_path(),
        icon=icon,
    )


def main() -> None:
    apply_app_identity()
    honor_install_profile()
    apply_webview2_browser_args()
    try:
        host = require_loopback_bind(os.getenv("CODECHAT_HOST", "127.0.0.1"))
    except ValueError as exc:
        show_error(str(exc))
        raise SystemExit(1)
    port = int(os.getenv("CODECHAT_PORT") or os.getenv("PORT") or "5000")
    url = ui_url(host, port)
    owns_window = False
    try:
        if not server_only_requested():
            if reuse_running_window():
                return
            owns_window = True
        if not (port_open(port) and http_ok(url)):
            server = threading.Thread(target=start_server, args=(host, port), daemon=True)
            server.start()
            wait_for_ui(url)
        threading.Thread(target=ensure_local_model, daemon=True).start()
        if server_only_requested():
            keep_server_alive()
            return
        try:
            start_native_window(url)
        except Exception as exc:
            if browser_fallback_allowed():
                show_error(
                    "CodeChat could not open its program window, so it opened the local page instead.\n"
                    f"{native_window_missing_help()}\n{exc}"
                )
                open_browser_fallback(url)
                return
            raise RuntimeError(f"{native_window_missing_help()}\n{exc}") from exc
    except Exception:
        show_error(traceback.format_exc())
        raise SystemExit(1)
    finally:
        if owns_window:
            release_window_lock()


if __name__ == "__main__":
    main()
