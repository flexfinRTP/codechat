"""Start and reload the local llama-server when the model or context size changes."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import threading
import time
from collections.abc import Mapping
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

import requests

import local_models
from paths import resolve_llm_root
from tokens import server_root

CONTEXT_CHOICES = (4096, 8192, 16384, 32768, 65536)
MOE_BY_CONTEXT = {
    4096: 34,
    8192: 35,
    16384: 36,
    32768: 38,
    65536: 40,
}

LLM_ROOT = resolve_llm_root()
_SERVER_NAME = "llama-server.exe" if os.name == "nt" else "llama-server"
SERVER_EXE = Path(os.getenv("LLAMA_SERVER_EXE", str(LLM_ROOT / "llama.cpp" / _SERVER_NAME)))
RUNTIME_PATH = LLM_ROOT / "runtime.json"
LOG_PATH = LLM_ROOT / "logs" / "llama-server.log"
OPENCODE_CONFIG = Path.home() / ".config" / "opencode" / "opencode.json"
CLINE_DATA_DIR = Path(os.getenv("CLINE_DATA_DIR", str(Path.home() / ".cline" / "data")))
CLINE_SETTINGS_DIR = CLINE_DATA_DIR / "settings"
DEFAULT_MODEL = "ornith-uncensored"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_DOWNLOAD_ENV = {
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
    "HUGGINGFACE_HUB_TOKEN",
    "LLAMA_ARG_HF_REPO",
    "LLAMA_ARG_HF_FILE",
    "LLAMA_ARG_HF_TOKEN",
    "LLAMA_ARG_MODEL_URL",
}

_reload_lock = threading.Lock()
_reloading = False
_offline_support: Optional[bool] = None
_offline_lock = threading.Lock()
_http_local = threading.local()
_props_lock = threading.Lock()
_props_cache: Dict[Tuple[Any, ...], Tuple[float, Optional[Dict[str, Any]]]] = {}
_PROPS_TTL_SEC = 2.0
_MODALITY_TTL_SEC = 10.0
_EMPTY_MODALITIES = {"vision": False, "video": False, "audio": False}


def llama_host() -> str:
    raw = (os.getenv("LLAMA_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    if raw.lower() in _LOOPBACK_HOSTS:
        return "127.0.0.1" if raw.lower() == "localhost" else raw
    return "127.0.0.1"


def llama_port() -> int:
    raw = (os.getenv("LLAMA_PORT") or "8080").strip() or "8080"
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError(f"LLAMA_PORT must be an integer, got {raw!r}") from exc
    if port < 1 or port > 65535:
        raise ValueError(f"LLAMA_PORT must be between 1 and 65535, got {port}")
    return port


def local_base_url() -> str:
    host = llama_host()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{llama_port()}/v1"


LLAMA_BASE_URL = local_base_url()


def _runtime_spec(record: Dict[str, Any]) -> Dict[str, Any]:
    mmproj = record.get("mmproj")
    return {
        "id": record["id"],
        "label": record["label"],
        "alias": record.get("alias") or record["id"],
        "path": Path(record["path"]),
        "kind": record.get("kind") or "dense",
        "mmproj": Path(mmproj) if mmproj else None,
        "builtin": bool(record.get("builtin")),
    }


class _CatalogMap(Mapping):
    """Live view of the local model catalog for existing MODELS importers."""

    def _specs(self) -> Dict[str, Dict[str, Any]]:
        return {record["id"]: _runtime_spec(record) for record in local_models._all_records()}

    def __getitem__(self, key: str) -> Dict[str, Any]:
        specs = self._specs()
        if key not in specs:
            raise KeyError(key)
        return specs[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._specs())

    def __len__(self) -> int:
        return len(self._specs())


MODELS = _CatalogMap()


def is_reloading() -> bool:
    return _reloading


def _set_reloading(value: bool) -> None:
    global _reloading
    _reloading = bool(value)


def normalize_context(value: Any) -> int:
    context = int(value)
    if context not in CONTEXT_CHOICES:
        allowed = ", ".join(str(item) for item in CONTEXT_CHOICES)
        raise ValueError(f"Context size must be one of: {allowed}")
    return context


def normalize_model(value: Any) -> str:
    model_id = str(value or "").strip()
    if model_id not in MODELS:
        allowed = ", ".join(MODELS)
        raise ValueError(f"Model must be one of: {allowed}")
    return model_id


def model_spec(model_id: str) -> Dict[str, Any]:
    return MODELS[normalize_model(model_id)]


def moe_for_context(context_window: int) -> int:
    return MOE_BY_CONTEXT[normalize_context(context_window)]


def clamp_max_tokens(max_tokens: int, context_window: int) -> int:
    ceiling = max(256, int(context_window) - 512)
    return max(1, min(int(max_tokens), ceiling))


def model_choices() -> List[Dict[str, Any]]:
    rows = []
    for spec in MODELS.values():
        rows.append({
            "id": spec["id"],
            "label": spec["label"],
            "alias": spec["alias"],
            "available": spec["path"].is_file(),
        })
    return rows


def read_runtime() -> Dict[str, Any]:
    fallback = {
        "model_id": DEFAULT_MODEL,
        "context_window": 16384,
        "n_cpu_moe": moe_for_context(16384),
    }
    if not RUNTIME_PATH.is_file():
        return fallback
    try:
        payload = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback
    context = int(payload.get("context_window") or 16384)
    if context not in CONTEXT_CHOICES:
        context = 16384
    model_id = str(payload.get("model_id") or DEFAULT_MODEL)
    if model_id not in MODELS:
        model_id = DEFAULT_MODEL
    return {
        "model_id": model_id,
        "context_window": context,
        "n_cpu_moe": int(payload.get("n_cpu_moe") or moe_for_context(context)),
    }


def write_runtime(context_window: int, model_id: Optional[str] = None) -> Dict[str, Any]:
    current = read_runtime()
    selected = normalize_model(model_id or current["model_id"])
    payload = {
        "model_id": selected,
        "context_window": normalize_context(context_window),
        "n_cpu_moe": moe_for_context(context_window),
    }
    RUNTIME_PATH.parent.mkdir(parents=True, exist_ok=True)
    RUNTIME_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def extract_n_ctx(payload: Dict[str, Any]) -> Optional[int]:
    if isinstance(payload.get("n_ctx"), int):
        return int(payload["n_ctx"])
    defaults = payload.get("default_generation_settings")
    if isinstance(defaults, dict):
        if isinstance(defaults.get("n_ctx"), int):
            return int(defaults["n_ctx"])
        params = defaults.get("params")
        if isinstance(params, dict) and isinstance(params.get("n_ctx"), int):
            return int(params["n_ctx"])
    return None


def _probe_session() -> requests.Session:
    session = getattr(_http_local, "session", None)
    if session is None:
        session = requests.Session()
        session.trust_env = False
        _http_local.session = session
    return session


def _http_get(url: str, timeout: float, policy=None):
    from netguard import check_url
    from policy import ChatPolicy, MODE_PRIVATE

    bound = policy if policy is not None else ChatPolicy(MODE_PRIVATE)
    check_url(url, bound)
    from netguard import is_loopback_ip, pin_url, resolve_host_ips
    from urllib.parse import urlparse

    expected = resolve_host_ips(urlparse(url).hostname or "")
    if bound.is_private and (not expected or not all(is_loopback_ip(ip) for ip in expected)):
        from policy import PolicyError
        raise PolicyError("Private policy allows loopback URLs only")
    pinned, host_header = pin_url(url, expected)
    return _probe_session().get(pinned, timeout=timeout, headers={"Host": host_header})


def _policy_cache_key(policy) -> Tuple[Any, ...]:
    if policy is None:
        return ("private", False, True)
    return (
        getattr(policy, "mode", None),
        bool(getattr(policy, "local_only_install", False)),
        bool(getattr(policy, "is_private", True)),
    )


def _props_cache_key(base_url: str, policy=None) -> Tuple[Any, ...]:
    return (server_root(base_url),) + _policy_cache_key(policy)


_slots_lock = threading.Lock()
_slots_cache: Dict[Tuple[Any, ...], Tuple[float, Optional[List[dict]]]] = {}
_SLOTS_TTL_SEC = 0.25


def invalidate_slots_cache() -> None:
    with _slots_lock:
        _slots_cache.clear()


def invalidate_runtime_caches() -> None:
    with _props_lock:
        _props_cache.clear()
    invalidate_slots_cache()


def read_slots(
    base_url: str,
    timeout: float = 0.6,
    policy=None,
    ttl: float = _SLOTS_TTL_SEC,
) -> Optional[List[dict]]:
    key = (server_root(base_url),) + _policy_cache_key(policy)
    now = time.monotonic()
    if ttl > 0:
        with _slots_lock:
            cached = _slots_cache.get(key)
            if cached is not None:
                fetched_at, payload = cached
                if now - fetched_at <= ttl:
                    return payload
    records: Optional[List[dict]] = None
    try:
        response = _http_get(f"{server_root(base_url)}/slots", timeout=timeout, policy=policy)
        if response.ok:
            payload = response.json()
            if isinstance(payload, list):
                records = [item for item in payload if isinstance(item, dict)]
            elif isinstance(payload, dict):
                for field in ("slots", "value"):
                    rows = payload.get(field)
                    if isinstance(rows, list):
                        records = [item for item in rows if isinstance(item, dict)]
                        break
    except (requests.RequestException, ValueError, TypeError, OSError):
        records = None
    except Exception as exc:
        from policy import PolicyError
        if not isinstance(exc, PolicyError):
            raise
        records = None
    with _slots_lock:
        _slots_cache[key] = (time.monotonic(), records)
    return records


def read_props(
    base_url: str,
    timeout: float = 3.0,
    policy=None,
    ttl: float = _PROPS_TTL_SEC,
    use_cache: bool = True,
) -> Optional[Dict[str, Any]]:
    key = _props_cache_key(base_url, policy)
    now = time.monotonic()
    if use_cache and ttl > 0:
        with _props_lock:
            cached = _props_cache.get(key)
            if cached is not None:
                fetched_at, payload = cached
                if now - fetched_at <= ttl and isinstance(payload, dict):
                    return payload
    try:
        response = _http_get(f"{server_root(base_url)}/props", timeout=timeout, policy=policy)
        if not response.ok:
            return None
        payload = response.json()
        if not isinstance(payload, dict):
            return None
    except (requests.RequestException, ValueError, TypeError):
        return None
    if use_cache:
        with _props_lock:
            _props_cache[key] = (time.monotonic(), payload)
    return payload


def read_server_context(
    base_url: str,
    timeout: float = 3.0,
    policy=None,
    use_cache: bool = True,
) -> Optional[int]:
    payload = read_props(base_url, timeout=timeout, policy=policy, ttl=_PROPS_TTL_SEC, use_cache=use_cache)
    if payload is None:
        return None
    return extract_n_ctx(payload)


def detect_vision(settings: Dict[str, Any]) -> bool:
    mode = settings.get("vision_mode", "auto")
    if mode == "on":
        return True
    if mode == "off":
        return False
    return read_modalities(settings["base_url"], policy=settings.get("_policy"))["vision"]


def detect_video(settings: Dict[str, Any]) -> bool:
    if settings.get("vision_mode", "auto") == "off":
        return False
    return read_modalities(settings["base_url"], policy=settings.get("_policy"))["video"]


def _modalities_from_props(payload: Optional[Dict[str, Any]]) -> Dict[str, bool]:
    empty = dict(_EMPTY_MODALITIES)
    if not isinstance(payload, dict):
        return empty
    modalities = payload.get("modalities")
    if not isinstance(modalities, dict):
        return empty
    return {
        "vision": bool(modalities.get("vision")),
        "video": bool(modalities.get("video")),
        "audio": bool(modalities.get("audio")),
    }


def read_modalities(base_url: str, timeout: float = 3.0, policy=None) -> Dict[str, bool]:
    payload = read_props(
        base_url,
        timeout=timeout,
        policy=policy,
        ttl=_MODALITY_TTL_SEC,
        use_cache=True,
    )
    return _modalities_from_props(payload)


def read_server_model(base_url: str, timeout: float = 3.0, policy=None) -> Optional[str]:
    try:
        response = _http_get(f"{base_url.rstrip('/')}/models", timeout=timeout, policy=policy)
        if not response.ok:
            return None
        payload = response.json()
        rows = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            model_id = rows[0].get("id")
            if isinstance(model_id, str) and model_id:
                return model_id
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        return None
    return None


def server_ready(base_url: str) -> bool:
    return read_server_context(base_url) is not None


def _resolve_reported_model_path(raw: str) -> Optional[Path]:
    text = str(raw or "").strip()
    if not text:
        return None
    candidate = Path(text)
    options = [candidate]
    if not candidate.is_absolute():
        options.extend([
            Path.cwd() / candidate,
            LLM_ROOT / candidate,
            SERVER_EXE.parent / candidate,
        ])
    for option in options:
        try:
            resolved = option.expanduser().resolve()
        except OSError:
            continue
        if resolved.is_file():
            return resolved
    return None


def verify_local_server() -> Tuple[bool, str]:
    """Fail closed unless CodeChat's llama-server is serving a catalog GGUF."""
    base = local_base_url()
    props_url = f"{server_root(base)}/props"
    try:
        response = _http_get(props_url, timeout=3.0)
    except requests.RequestException as exc:
        return False, (
            f"CodeChat's llama-server is not reachable at {base} ({exc}). "
            "Start the local server and confirm it is bound to loopback."
        )
    if not response.ok:
        return False, (
            f"CodeChat's llama-server at {base} returned HTTP {response.status_code} for /props. "
            "Private mode requires the CodeChat-managed local server."
        )
    try:
        payload = response.json()
    except ValueError:
        return False, f"CodeChat's llama-server at {base} returned invalid JSON from /props."
    if not isinstance(payload, dict):
        return False, f"CodeChat's llama-server at {base} returned an unexpected /props payload."
    raw_path = payload.get("model_path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False, (
            f"The server at {base} did not report model_path. "
            "Private mode accepts only CodeChat's llama-server running a catalog GGUF file."
        )
    resolved = _resolve_reported_model_path(raw_path)
    if resolved is None:
        return False, (
            f"Server model_path {raw_path!r} is not an existing local file. "
            "Point llama-server at a catalog GGUF on this machine."
        )
    if local_models._is_network_path(str(resolved)):
        return False, (
            f"Server model_path {resolved} is on a network share. "
            "Private mode requires a local GGUF file."
        )
    match = local_models.find_by_file(resolved)
    if match is None:
        return False, (
            f"Server model_path {resolved} is not in the local model catalog. "
            "Add the GGUF in CodeChat or switch to a catalog model, then reload."
        )
    return True, f"Local server is running catalog model {match['id']} from {resolved}."


def _port_from_base_url(base_url: str) -> int:
    parsed = urlparse(base_url)
    if parsed.port:
        return int(parsed.port)
    return 443 if parsed.scheme == "https" else 80


_AF_INET = 2
_AF_INET6 = 23
_TCP_TABLE_OWNER_PID_LISTENER = 3
_MIB_TCP_STATE_LISTEN = 2
_ERROR_INSUFFICIENT_BUFFER = 122
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_VM_READ = 0x0010


class _MIB_TCPROW_OWNER_PID(ctypes.Structure):
    _fields_ = [
        ("dwState", wintypes.DWORD),
        ("dwLocalAddr", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("dwRemoteAddr", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
        ("dwOwningPid", wintypes.DWORD),
    ]


class _MIB_TCP6ROW_OWNER_PID(ctypes.Structure):
    _fields_ = [
        ("ucLocalAddr", ctypes.c_ubyte * 16),
        ("dwLocalScopeId", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("ucRemoteAddr", ctypes.c_ubyte * 16),
        ("dwRemoteScopeId", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
        ("dwState", wintypes.DWORD),
        ("dwOwningPid", wintypes.DWORD),
    ]


def _tcp_port(raw: int) -> int:
    return socket.ntohs(int(raw) & 0xFFFF)


def _extended_tcp_listener_pids(port: int, family: int) -> List[int]:
    iphlpapi = ctypes.WinDLL("iphlpapi")
    get_table = iphlpapi.GetExtendedTcpTable
    get_table.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
        wintypes.ULONG,
        ctypes.c_int,
        wintypes.ULONG,
    ]
    get_table.restype = wintypes.DWORD
    size = wintypes.DWORD(0)
    result = get_table(None, ctypes.byref(size), True, family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
    if result not in (0, _ERROR_INSUFFICIENT_BUFFER) or size.value == 0:
        if result == 0:
            return []
        raise OSError(f"GetExtendedTcpTable size query failed: {result}")
    buf = ctypes.create_string_buffer(size.value)
    result = get_table(buf, ctypes.byref(size), True, family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
    if result != 0:
        raise OSError(f"GetExtendedTcpTable failed: {result}")
    count = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value
    pids: List[int] = []
    offset = ctypes.sizeof(wintypes.DWORD)
    if family == _AF_INET6:
        row_type = _MIB_TCP6ROW_OWNER_PID
    else:
        row_type = _MIB_TCPROW_OWNER_PID
    row_size = ctypes.sizeof(row_type)
    for index in range(int(count)):
        row = row_type.from_buffer_copy(buf, offset + index * row_size)
        if int(row.dwState) != _MIB_TCP_STATE_LISTEN:
            continue
        if _tcp_port(row.dwLocalPort) != int(port):
            continue
        pid = int(row.dwOwningPid)
        if pid > 0:
            pids.append(pid)
    return pids


def _listener_pids_netstat(port: int) -> List[int]:
    completed = subprocess.run(
        ["netstat", "-ano", "-p", "tcp"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    wanted = int(port)
    pids: List[int] = []
    seen = set()
    for line in (completed.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        if parts[0].upper() != "TCP":
            continue
        if parts[3].upper() != "LISTENING":
            continue
        local = parts[1]
        if local.startswith("["):
            close = local.rfind("]:")
            if close < 0:
                continue
            port_text = local[close + 2 :]
        else:
            colon = local.rfind(":")
            if colon < 0:
                continue
            port_text = local[colon + 1 :]
        if not port_text.isdigit() or int(port_text) != wanted:
            continue
        pid_text = parts[-1]
        if pid_text.isdigit():
            pid = int(pid_text)
            if pid not in seen:
                seen.add(pid)
                pids.append(pid)
    return pids


def _listener_pids_windows(port: int) -> List[int]:
    try:
        found = []
        seen = set()
        for family in (_AF_INET, _AF_INET6):
            for pid in _extended_tcp_listener_pids(port, family):
                if pid not in seen:
                    seen.add(pid)
                    found.append(pid)
        return found
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return _listener_pids_netstat(port)


def _listener_pids(port: int) -> List[int]:
    if os.name == "nt":
        return _listener_pids_windows(port)
    completed = subprocess.run(
        ["lsof", "-ti", f"tcp:{int(port)}", "-sTCP:LISTEN"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    pids = []
    for line in (completed.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def _process_path_windows(pid: int) -> str:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if handle:
        try:
            size = wintypes.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            kernel32.CloseHandle(handle)
    handle = kernel32.OpenProcess(_PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ, False, int(pid))
    if not handle:
        return ""
    try:
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetModuleFileNameExW.argtypes = [
            wintypes.HANDLE,
            wintypes.HMODULE,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        psapi.GetModuleFileNameExW.restype = wintypes.DWORD
        buf = ctypes.create_unicode_buffer(32768)
        written = psapi.GetModuleFileNameExW(handle, None, buf, 32768)
        if written:
            return buf.value
    except (AttributeError, OSError, ValueError):
        return ""
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _process_path(pid: int) -> str:
    if os.name != "nt":
        proc = Path(f"/proc/{int(pid)}/exe")
        if proc.exists():
            return str(proc.resolve())
        completed = subprocess.run(
            ["ps", "-p", str(int(pid)), "-o", "comm="],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return (completed.stdout or "").strip()
    try:
        return _process_path_windows(pid)
    except (AttributeError, OSError, ValueError):
        return ""


def stop_llama_server(base_url: str) -> None:
    invalidate_runtime_caches()
    port = _port_from_base_url(base_url)
    for pid in _listener_pids(port):
        path = _process_path(pid).lower()
        if "llama-server" not in Path(path).name:
            raise RuntimeError(f"Port {port} is held by another process: {path or pid}")
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=20,
            )
        else:
            os.kill(pid, 15)
    deadline = time.time() + 20
    poll = 0.15 if os.name == "nt" else 0.4
    while time.time() < deadline:
        if not _listener_pids(port):
            invalidate_runtime_caches()
            return
        time.sleep(poll)
    raise RuntimeError(f"llama-server did not release port {port}")


def llama_supports_offline(force: bool = False) -> Optional[bool]:
    """Return True/False when --help can be read, otherwise None for launch-time detection."""
    global _offline_support
    with _offline_lock:
        if _offline_support is not None and not force:
            return _offline_support
        if not SERVER_EXE.is_file():
            return None
        try:
            completed = subprocess.run(
                [str(SERVER_EXE), "--help"],
                capture_output=True,
                text=True,
                timeout=20,
                cwd=str(SERVER_EXE.parent),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        blob = f"{completed.stdout or ''}\n{completed.stderr or ''}"
        _offline_support = "--offline" in blob
        return _offline_support


def launch_args(context_window: int, model_id: str) -> List[str]:
    spec = model_spec(model_id)
    context_window = normalize_context(context_window)
    args = [
        str(SERVER_EXE),
        "-m", str(spec["path"]),
        "--alias", spec["alias"],
        "--host", llama_host(),
        "--port", str(llama_port()),
    ]
    supported = llama_supports_offline()
    if supported is not False:
        args.append("--offline")
    args.extend([
        "-ngl", "99",
        "-fa", "on",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "-c", str(context_window),
        "-t", "16",
        "-tb", "16",
        "-b", "2048",
        "-ub", "512",
        "-np", "1",
        "--cache-reuse", "256",
        "--cache-ram", "8192",
        "--jinja",
    ])
    mmproj = spec.get("mmproj")
    if mmproj and Path(mmproj).is_file():
        args.extend(["--mmproj", str(mmproj), "--no-mmproj-offload", "--image-min-tokens", "1024"])
    if spec["kind"] == "qwen4-moe":
        args.extend([
            "--n-cpu-moe", str(moe_for_context(context_window)),
            "--moe-cache-mib", "1024",
            "--load-mode", "mmap",
            "--lazy-mode", "on",
            "-ot", "per_layer_token_embd=CPU",
            "--temp", "0.7",
            "--top-p", "0.95",
            "--top-k", "20",
        ])
    args.extend([
        "--reasoning", "on",
        "--reasoning-format", "deepseek",
    ])
    if spec["kind"] != "qwen4-moe":
        args.extend([
            "--temp", "0.6",
            "--top-p", "0.95",
            "--top-k", "20",
        ])
    return args


def _launch_env() -> Dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.upper() in _DOWNLOAD_ENV:
            env.pop(key, None)
    env["LLAMA_ARG_OFFLINE"] = "1"
    env["LLAMA_ARG_HOST"] = llama_host()
    env["LLAMA_ARG_PORT"] = str(llama_port())
    return env


def start_llama_server(context_window: int, model_id: Optional[str] = None) -> None:
    invalidate_runtime_caches()
    selected = normalize_model(model_id or read_runtime()["model_id"])
    spec = model_spec(selected)
    if not SERVER_EXE.is_file():
        raise FileNotFoundError(f"llama-server not found at {SERVER_EXE}")
    if not spec["path"].is_file():
        raise FileNotFoundError(f"Model file not found at {spec['path']}")
    context_window = normalize_context(context_window)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    log_handle = open(LOG_PATH, "a", encoding="utf-8")
    popen_kwargs = {
        "cwd": str(SERVER_EXE.parent),
        "stdout": log_handle,
        "stderr": subprocess.STDOUT,
        "env": _launch_env(),
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        popen_kwargs["start_new_session"] = True
    args = launch_args(context_window, selected)
    try:
        proc = subprocess.Popen(args, **popen_kwargs)
        if llama_supports_offline() is None and "--offline" in args:
            time.sleep(0.8)
            if proc.poll() is not None:
                retry = [item for item in args if item != "--offline"]
                subprocess.Popen(retry, **popen_kwargs)
    finally:
        log_handle.close()


def wait_for_ready(base_url: str, context_window: int, model_id: str, timeout_sec: int = 240) -> int:
    alias = model_spec(model_id)["alias"]
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        loaded = read_server_context(base_url, timeout=2.0, use_cache=False)
        served = read_server_model(base_url, timeout=2.0)
        if loaded == context_window and served == alias:
            return loaded
        time.sleep(1)
    raise TimeoutError(f"llama-server did not load {alias} at context {context_window}")


def advertised_inputs(spec: Dict[str, Any], loaded_alias: Optional[str], live: Optional[Dict[str, bool]]) -> List[str]:
    inputs = ["text"]
    if loaded_alias and spec.get("alias") == loaded_alias and live is not None:
        if live.get("vision"):
            inputs.append("image")
        if live.get("video"):
            inputs.append("video")
    return inputs


def sync_opencode(context_window: int, max_tokens: int, model_id: Optional[str] = None) -> None:
    if not OPENCODE_CONFIG.is_file():
        return
    selected = normalize_model(model_id or read_runtime()["model_id"])
    loaded_alias = read_server_model(local_base_url())
    live = read_modalities(local_base_url()) if loaded_alias else None
    try:
        payload = json.loads(OPENCODE_CONFIG.read_text(encoding="utf-8"))
        provider = payload["providers"]["llamacpp"]
        models = provider.setdefault("models", {})
        output_limit = clamp_max_tokens(max_tokens, context_window)
        for spec in MODELS.values():
            inputs = advertised_inputs(spec, loaded_alias, live)
            entry = models.setdefault(spec["alias"], {
                "name": spec["label"],
                "capabilities": {"tools": True, "input": inputs, "output": ["text"]},
                "limit": {},
            })
            entry["name"] = spec["label"]
            entry["capabilities"] = {"tools": True, "input": inputs, "output": ["text"]}
            entry.setdefault("limit", {})
            entry["limit"]["context"] = int(context_window)
            entry["limit"]["output"] = output_limit
        payload["model"] = f"llamacpp/{MODELS[selected]['alias']}"
        OPENCODE_CONFIG.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return


def _cline_model_entry(
    spec: Dict[str, Any],
    context_window: int,
    max_tokens: int,
    inputs: List[str],
) -> Dict[str, Any]:
    output_limit = clamp_max_tokens(max_tokens, context_window)
    sees_images = "image" in inputs
    capabilities = ["streaming", "tools"]
    if sees_images:
        capabilities.append("images")
    if "video" in inputs:
        capabilities.append("video")
    return {
        "id": spec["alias"],
        "name": spec["label"],
        "contextWindow": int(context_window),
        "maxTokens": output_limit,
        "supportsVision": sees_images,
        "supportsAttachments": True,
        "capabilities": capabilities,
        "modalities": {"input": list(inputs), "output": ["text"]},
    }


def _cline_provider_capabilities(inputs: List[str]) -> List[str]:
    capabilities = ["streaming", "tools"]
    if "image" in inputs:
        capabilities.append("vision")
    if "video" in inputs:
        capabilities.append("video")
    return capabilities


def sync_cline(context_window: int, max_tokens: int, model_id: Optional[str] = None) -> None:
    selected = normalize_model(model_id or read_runtime()["model_id"])
    alias = MODELS[selected]["alias"]
    output_limit = clamp_max_tokens(max_tokens, context_window)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    base_url = local_base_url()
    loaded_alias = read_server_model(base_url)
    live = read_modalities(base_url) if loaded_alias else None
    selected_inputs = advertised_inputs(MODELS[selected], loaded_alias, live)
    provider_caps = _cline_provider_capabilities(selected_inputs)
    try:
        CLINE_SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
        models_path = CLINE_SETTINGS_DIR / "models.json"
        providers_path = CLINE_SETTINGS_DIR / "providers.json"
        models_payload: Dict[str, Any] = {"version": 1, "providers": {}}
        if models_path.is_file():
            loaded = json.loads(models_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                models_payload.update(loaded)
                models_payload.setdefault("providers", {})
        models_payload["version"] = 1
        models_payload["providers"]["openai-compatible"] = {
            "provider": {
                "name": "llama.cpp",
                "baseUrl": base_url,
                "defaultModelId": alias,
                "protocol": "openai-chat",
                "client": "openai-compatible",
                "capabilities": list(provider_caps),
            },
            "models": {
                spec["alias"]: _cline_model_entry(
                    spec,
                    context_window,
                    max_tokens,
                    advertised_inputs(spec, loaded_alias, live),
                )
                for spec in MODELS.values()
            },
        }
        models_path.write_text(json.dumps(models_payload, indent=2) + "\n", encoding="utf-8")

        providers_payload: Dict[str, Any] = {
            "version": 1,
            "modes": {},
            "providers": {},
        }
        if providers_path.is_file():
            loaded = json.loads(providers_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                providers_payload.update(loaded)
                providers_payload.setdefault("providers", {})
                providers_payload.setdefault("modes", {})
        providers_payload["version"] = 1
        providers_payload["lastUsedProvider"] = "openai-compatible"
        providers_payload["providers"]["openai-compatible"] = {
            "settings": {
                "provider": "openai-compatible",
                "client": "openai-compatible",
                "protocol": "openai-chat",
                "baseUrl": base_url,
                "apiKey": "local",
                "model": alias,
                "contextWindow": int(context_window),
                "maxTokens": output_limit,
                "capabilities": list(provider_caps),
            },
            "updatedAt": now,
            "tokenSource": "manual",
        }
        providers_path.write_text(json.dumps(providers_payload, indent=2) + "\n", encoding="utf-8")
    except (OSError, TypeError, json.JSONDecodeError, ValueError):
        return


def _reload(base_url: str, context_window: int, model_id: str, max_tokens: int) -> Dict[str, Any]:
    invalidate_runtime_caches()
    context_window = normalize_context(context_window)
    model_id = normalize_model(model_id)
    alias = model_spec(model_id)["alias"]
    loaded = read_server_context(base_url, use_cache=False)
    served = read_server_model(base_url)
    needs_reload = loaded != context_window or served != alias
    if needs_reload:
        previous = read_runtime()
        if loaded is not None or _listener_pids(_port_from_base_url(base_url)):
            stop_llama_server(base_url)
        try:
            start_llama_server(context_window, model_id)
            loaded = wait_for_ready(base_url, context_window, model_id)
        except Exception:
            try:
                if _listener_pids(_port_from_base_url(base_url)):
                    stop_llama_server(base_url)
                start_llama_server(previous["context_window"], previous["model_id"])
                wait_for_ready(base_url, previous["context_window"], previous["model_id"])
            except Exception:
                pass
            raise
    runtime = write_runtime(context_window, model_id)
    sync_opencode(context_window, max_tokens, model_id)
    sync_cline(context_window, max_tokens, model_id)
    return {
        "model_id": model_id,
        "model_alias": alias,
        "model_label": model_spec(model_id)["label"],
        "context_window": context_window,
        "server_context": loaded,
        "server_model": read_server_model(base_url),
        "n_cpu_moe": runtime["n_cpu_moe"],
        "server_ready": True,
        "context_choices": list(CONTEXT_CHOICES),
        "model_choices": model_choices(),
    }


def apply_context(base_url: str, context_window: int, max_tokens: int) -> Dict[str, Any]:
    with _reload_lock:
        _set_reloading(True)
        try:
            return _reload(base_url, context_window, read_runtime()["model_id"], max_tokens)
        finally:
            _set_reloading(False)


def apply_model(base_url: str, model_id: str, context_window: int, max_tokens: int) -> Dict[str, Any]:
    with _reload_lock:
        _set_reloading(True)
        try:
            return _reload(base_url, context_window, model_id, max_tokens)
        finally:
            _set_reloading(False)


def runtime_status(base_url: str, saved_context: int, policy=None) -> Dict[str, Any]:
    props = read_props(base_url, policy=policy, ttl=_PROPS_TTL_SEC)
    loaded = extract_n_ctx(props) if props is not None else None
    runtime = read_runtime()
    spec = model_spec(runtime["model_id"])
    served = read_server_model(base_url, policy=policy) if loaded is not None else None
    modalities = _modalities_from_props(props) if loaded is not None else dict(_EMPTY_MODALITIES)
    return {
        "context_window": saved_context,
        "server_context": loaded,
        "server_ready": loaded is not None,
        "reloading": is_reloading(),
        "server_model": served,
        "model_id": runtime["model_id"],
        "model_alias": spec["alias"],
        "model_label": spec["label"],
        "model_ready": served == spec["alias"],
        "vision_detected": modalities["vision"],
        "video_detected": modalities["video"],
        "n_cpu_moe": runtime["n_cpu_moe"],
        "context_choices": list(CONTEXT_CHOICES),
        "model_choices": model_choices(),
        "runtime_context": runtime["context_window"],
    }
