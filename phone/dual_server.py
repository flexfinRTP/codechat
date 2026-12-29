"""HTTP or HTTPS on the same setup port, so iPhone Safari can upgrade the URL."""

from __future__ import annotations

import socket
import ssl
from typing import Optional

from werkzeug.serving import ThreadedWSGIServer


class DualProtocolWSGIServer(ThreadedWSGIServer):
    """Accept plain HTTP and TLS ClientHello on one port."""

    def __init__(self, host, port, app, tls_context: ssl.SSLContext):
        super().__init__(host, port, app, None, False, None, fd=None)
        self.tls_context = tls_context

    def get_request(self):
        conn, addr = self.socket.accept()
        conn.settimeout(15)
        first = b""
        try:
            first = conn.recv(1, socket.MSG_PEEK)
        except OSError:
            first = b""
        if first[:1] == b"\x16":
            conn = self.tls_context.wrap_socket(conn, server_side=True)
        conn.settimeout(None)
        return conn, addr


def make_dual_server(host: str, port: int, app, tls_context: ssl.SSLContext) -> DualProtocolWSGIServer:
    return DualProtocolWSGIServer(host, port, app, tls_context)
