"""Start the CodeChat phone chat server on the LAN."""

from __future__ import annotations

import os
import ssl
import sys
import threading

from werkzeug.serving import make_server

from phone.dual_server import make_dual_server

from launcher import start_model
from paths import resolve_llm_root
from phone.auth import ensure_pin
from phone.certs import ensure_certs, server_cert_path, server_key_path
from phone.lan import PHONE_PORT, SETUP_PORT, ensure_firewall_rule, primary_lan_ip
from phone.app import create_app, create_setup_app
from phone.voice import kokoro_ready, whisper_ready
from runtime_control import local_base_url, read_runtime, wait_for_ready


def _tls_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(server_cert_path()), str(server_key_path()))
    return context


def _serve_setup(host: str) -> None:
    server = make_dual_server(host, SETUP_PORT, create_setup_app(), _tls_context())
    server.serve_forever()


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except Exception:
        pass
    os.environ.setdefault("LLM_ROOT", str(resolve_llm_root()))
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    print("Preparing CodeChat Phone...")
    pin = ensure_pin()
    certs = ensure_certs()
    lan_ip = certs["lan_ip"] or primary_lan_ip()
    firewall = ensure_firewall_rule(PHONE_PORT)
    print("Starting the local model if needed...")
    try:
        start_model()
        runtime = read_runtime()
        wait_for_ready(local_base_url(), runtime["context_window"], runtime["model_id"])
    except Exception as exc:
        print(f"Model is not ready yet: {exc}")

    bind_host = "0.0.0.0"
    setup_thread = threading.Thread(target=_serve_setup, args=(bind_host,), daemon=True)
    setup_thread.start()

    app = create_app()
    server = make_server(bind_host, PHONE_PORT, app, threaded=True, ssl_context=_tls_context())

    print()
    print("CodeChat Phone is ready.")
    print(f"  Setup (install certificate): http://{lan_ip}:{SETUP_PORT}/setup")
    print(f"  Setup if Safari uses HTTPS:  https://{lan_ip}:{SETUP_PORT}/setup")
    print(f"  Phone chat:                  https://{lan_ip}:{PHONE_PORT}/")
    print(f"  PIN:                         {pin}")
    print(f"  Voice in:                    {'ready' if whisper_ready() else 'missing Whisper files'}")
    print(f"  Spoken replies:              {'ready' if kokoro_ready() else 'missing Kokoro files'}")
    if firewall and firewall not in {"present", "added"}:
        print("  Firewall:                    allow TCP 5080 and 5443 from the local subnet if the phone cannot connect.")
        print(f"                               {firewall}")
    print("Phone chats stay on this PC. Desktop CodeChat can open and continue them.")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
