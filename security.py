"""Loopback bind, Host/Origin checks, per-process token, and workspace confinement."""

from __future__ import annotations

import hmac
import secrets
import threading
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import urlparse

from flask import Response, jsonify, request

from paths import data_root, is_network_path, normalize_user_path, reject_network_path

TOKEN_HEADER = "X-CodeChat-Token"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
PROTECTED_DATA_NAMES = frozenset({
    "conversations.db",
    "install.json",
    "permissions.json",
    "mcp.json",
    "mcp_approvals.json",
    "models.json",
    ".env",
    "conversations.db-wal",
    "conversations.db-shm",
    "conversations.db-journal",
})
FILE_CONTENT_PREFIXES = (
    "/read-file",
    "/workspace-media",
    "/workspace-image",
    "/uploads/",
)

_token = secrets.token_urlsafe(32)
_workspaces: set[str] = set()
_workspace_lock = threading.Lock()


def current_token() -> str:
    """Return the per-process request token."""
    return _token


def auth_headers(extra: Optional[dict] = None) -> dict:
    """Headers that let Flask test_client calls pass Host and token checks."""
    headers = {
        "Host": "127.0.0.1",
        TOKEN_HEADER: current_token(),
    }
    if extra:
        headers.update(extra)
    return headers


def flask_test_client(flask_app):
    """Wrap Flask's test client so requests include loopback Host and the token."""
    client = flask_app.test_client()
    original_open = client.open

    def open_with_auth(*args, **kwargs):
        headers = dict(kwargs.get("headers") or {})
        headers.setdefault("Host", "127.0.0.1")
        method = str(kwargs.get("method") or "GET").upper()
        if args and hasattr(args[0], "method"):
            method = str(args[0].method or method).upper()
        if method in UNSAFE_METHODS:
            headers.setdefault(TOKEN_HEADER, current_token())
        kwargs["headers"] = headers
        return original_open(*args, **kwargs)

    client.open = open_with_auth
    return client


def hostname_from_host_header(host_header: str) -> str:
    host = (host_header or "").strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return ""
        return host[1:end]
    if host.count(":") == 1:
        return host.rsplit(":", 1)[0]
    return host


def is_loopback_hostname(hostname: str) -> bool:
    return (hostname or "").strip().lower() in LOOPBACK_HOSTNAMES


def is_loopback_host_header(host_header: str) -> bool:
    return is_loopback_hostname(hostname_from_host_header(host_header))


def require_loopback_bind(host: Optional[str]) -> str:
    """Return a loopback bind host or raise ValueError with a clear message."""
    raw = (host or "").strip() or "127.0.0.1"
    candidate = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    if not is_loopback_hostname(candidate):
        raise ValueError(
            "CODECHAT_HOST must be a loopback address "
            f"(127.0.0.1, localhost, or ::1); got {raw!r}"
        )
    return candidate


def origin_matches_host(origin: str, host_header: str) -> bool:
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    origin_host = parsed.netloc.strip().lower()
    request_host = (host_header or "").strip().lower()
    if origin_host == request_host:
        return True
    origin_name = hostname_from_host_header(origin_host)
    request_name = hostname_from_host_header(request_host)
    origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    request_port = _port_from_host_header(request_host)
    return (
        origin_name == request_name
        and origin_port == request_port
        and is_loopback_hostname(origin_name)
        and is_loopback_hostname(request_name)
    )


def _port_from_host_header(host_header: str) -> int:
    host = (host_header or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end != -1 and len(host) > end + 1 and host[end + 1] == ":":
            try:
                return int(host[end + 2 :])
            except ValueError:
                return 80
        return 80
    if host.count(":") == 1:
        try:
            return int(host.rsplit(":", 1)[1])
        except ValueError:
            return 80
    return 80


def _normalize_workspace(path: str) -> Optional[str]:
    if not path:
        return None
    text = normalize_user_path(path)
    if not text:
        return None
    if is_network_path(text):
        return None
    try:
        resolved = Path(text).resolve()
    except (OSError, RuntimeError):
        return None
    if is_network_path(str(resolved)):
        return None
    if resolved.is_file():
        resolved = resolved.parent
    if not resolved.is_dir():
        return None
    return str(resolved)


def register_workspace(path: Optional[str]) -> Optional[str]:
    """Record a workspace the user explicitly set. Returns the resolved path."""
    resolved = _normalize_workspace(path or "")
    if not resolved:
        return None
    with _workspace_lock:
        _workspaces.add(resolved)
    return resolved


def registered_workspaces() -> list[str]:
    with _workspace_lock:
        return sorted(_workspaces)


def clear_registered_workspaces() -> None:
    """Reset the in-memory workspace set. Used by tests."""
    with _workspace_lock:
        _workspaces.clear()


def load_workspaces(paths: Iterable[Optional[str]]) -> None:
    for path in paths:
        register_workspace(path)


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def upload_root() -> Path:
    return (data_root() / "uploads").resolve()


def is_upload_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return False
    return is_within(resolved, upload_root())


def is_protected_data_path(path: Path) -> bool:
    """True when path resolves to a CodeChat data-dir file that HTTP must not write."""
    try:
        resolved = path.resolve()
        root = data_root().resolve()
    except (OSError, RuntimeError):
        return False
    if resolved.parent != root:
        return False
    name = resolved.name.lower()
    protected = {item.lower() for item in PROTECTED_DATA_NAMES}
    if name in protected:
        return True
    return name.startswith("conversations.db-")


def containing_workspace(path: Path) -> Optional[Path]:
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return None
    for workspace in registered_workspaces():
        root = Path(workspace)
        if is_within(resolved, root):
            return root
    return None


def path_is_in_registered_workspace(path: Path) -> bool:
    return containing_workspace(path) is not None


def confine_to_workspaces(path: str, *, write: bool = False) -> Path:
    """Resolve path (following symlinks) and require it to sit in a registered workspace."""
    raw = (path or "").strip()
    if not raw:
        raise ValueError("Path is required")
    reject_network_path(raw)
    resolved = Path(raw).resolve()
    reject_network_path(str(resolved))
    if is_protected_data_path(resolved):
        raise PermissionError("Refusing to access CodeChat data files")
    if containing_workspace(resolved) is None:
        raise PermissionError("Path is outside the registered workspace")
    return resolved


def confine_to_workspace(path: str, workspace: str, *, write: bool = False) -> Path:
    """Resolve path inside one explicit workspace that the user has registered."""
    registered = require_registered_workspace(workspace)
    raw = (path or "").strip()
    if not raw:
        raise ValueError("Path is required")
    reject_network_path(raw)
    reject_network_path(registered)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = Path(registered) / raw
    resolved = candidate.resolve()
    reject_network_path(str(resolved))
    if is_protected_data_path(resolved):
        raise PermissionError("Refusing to access CodeChat data files")
    if not is_within(resolved, Path(registered)):
        raise PermissionError("Path is outside the workspace")
    return resolved


def require_registered_workspace(workspace: Optional[str]) -> str:
    normalized = _normalize_workspace(workspace or "")
    if not normalized:
        raise PermissionError("A workspace is required")
    if normalized not in set(registered_workspaces()):
        raise PermissionError("A registered workspace is required")
    return normalized


def _deny(message: str, status: int = 403):
    if request.path.startswith("/workspace-media") or request.path.startswith("/workspace-image") or request.path.startswith("/uploads/"):
        return Response(message, status=status, mimetype="text/plain")
    return jsonify({"error": message}), status


def _check_host(req):
    host = req.host or req.headers.get("Host") or ""
    if not is_loopback_host_header(host):
        return _deny("Host is not allowed", 403)
    return None


def _check_unsafe(req):
    origin = (req.headers.get("Origin") or "").strip()
    if origin and not origin_matches_host(origin, req.host or req.headers.get("Host") or ""):
        return _deny("Origin does not match Host", 403)
    provided = req.headers.get(TOKEN_HEADER) or ""
    expected = current_token()
    if not provided or not hmac.compare_digest(provided, expected):
        return _deny("Missing or invalid request token", 403)
    return None


def _check_file_get(req):
    site = (req.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site == "cross-site":
        return _deny("Cross-site file reads are not allowed", 403)
    return None


def _is_file_content_get(req) -> bool:
    if req.method != "GET":
        return False
    path = req.path or ""
    return any(path == prefix or path.startswith(prefix) for prefix in FILE_CONTENT_PREFIXES)


def init_security(app, workspace_loader: Optional[Callable[[], Iterable[Optional[str]]]] = None) -> None:
    """Install Host, Origin, token, and response-header checks on the Flask app."""
    if workspace_loader:
        load_workspaces(workspace_loader())

    @app.before_request
    def _enforce_request_security():
        denied = _check_host(request)
        if denied:
            return denied
        if request.method in UNSAFE_METHODS:
            denied = _check_unsafe(request)
            if denied:
                return denied
        if _is_file_content_get(request):
            denied = _check_file_get(request)
            if denied:
                return denied
        return None

    @app.after_request
    def _security_headers(response: Response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        # Strict CSP for every chat. Remote media/embeds stay blocked even if JS is bypassed.
        # Connected chats open remote media in the system browser instead of inline frames.
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "media-src 'self' data: blob:; "
            "font-src 'self'; "
            "connect-src 'self'; "
            "frame-src 'self' blob:; "
            "worker-src 'self' blob:; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors 'none'"
        )
        return response
