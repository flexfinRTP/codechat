"""Start and reload the local llama-server when the model or context size changes."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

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
LLAMA_BASE_URL = "http://127.0.0.1:8080/v1"

MODELS = {
    "ornith-uncensored": {
        "id": "ornith-uncensored",
        "label": "Ornith",
        "alias": "ornith-uncensored",
        "path": Path(os.getenv(
            "ORNITH_MODEL_PATH",
            str(LLM_ROOT / "models" / "ornith-1.5-9b-uncensored" / "Ornith-1.5-9B-Uncensored-Q4_K_M.gguf"),
        )),
        "kind": "dense",
        "mmproj": Path(os.getenv(
            "ORNITH_MMPROJ_PATH",
            str(LLM_ROOT / "models" / "ornith-1.5-9b-uncensored" / "mmproj-Ornith-1.5-9B-BF16.gguf"),
        )),
    },
    "unbound-v2": {
        "id": "unbound-v2",
        "label": "Qwen4",
        "alias": "unbound-v2",
        "path": Path(os.getenv(
            "LLAMA_MODEL_PATH",
            str(LLM_ROOT / "models" / "unbound-iq4xs" / "IQ4_XS" / "Qwen4-35B-A3B-Unbound-IQ4_XS-00001-of-00002.gguf"),
        )),
        "kind": "qwen4-moe",
        "mmproj": Path(os.getenv(
            "QWEN4_MMPROJ_PATH",
            str(LLM_ROOT / "models" / "unbound-iq4xs" / "mmproj-Q8_0.gguf"),
        )),
    },
}
DEFAULT_MODEL = "ornith-uncensored"

_reload_lock = threading.Lock()
_reloading = False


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
    ceiling = max(256, context_window // 2)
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


def read_server_context(base_url: str, timeout: float = 3.0) -> Optional[int]:
    try:
        response = requests.get(f"{server_root(base_url)}/props", timeout=timeout)
        if not response.ok:
            return None
        payload = response.json()
        if isinstance(payload, dict):
            return extract_n_ctx(payload)
    except (requests.RequestException, ValueError, TypeError):
        return None
    return None


def read_modalities(base_url: str, timeout: float = 3.0) -> Dict[str, bool]:
    empty = {"vision": False, "video": False, "audio": False}
    try:
        response = requests.get(f"{server_root(base_url)}/props", timeout=timeout)
        if not response.ok:
            return empty
        payload = response.json()
        modalities = payload.get("modalities") if isinstance(payload, dict) else None
        if not isinstance(modalities, dict):
            return empty
        return {
            "vision": bool(modalities.get("vision")),
            "video": bool(modalities.get("video")),
            "audio": bool(modalities.get("audio")),
        }
    except (requests.RequestException, ValueError, TypeError):
        return empty


def read_server_model(base_url: str, timeout: float = 3.0) -> Optional[str]:
    try:
        response = requests.get(f"{base_url.rstrip('/')}/models", timeout=timeout)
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


def _port_from_base_url(base_url: str) -> int:
    parsed = urlparse(base_url)
    if parsed.port:
        return int(parsed.port)
    return 443 if parsed.scheme == "https" else 80


def _listener_pids(port: int) -> List[int]:
    if os.name == "nt":
        command = (
            f"(Get-NetTCPConnection -LocalPort {int(port)} -State Listen "
            "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)"
        )
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=20,
        )
        lines = (completed.stdout or "").splitlines()
    else:
        completed = subprocess.run(
            ["lsof", "-ti", f"tcp:{int(port)}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        lines = (completed.stdout or "").splitlines()
    pids = []
    for line in lines:
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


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
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue).Path"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return (completed.stdout or "").strip()


def stop_llama_server(base_url: str) -> None:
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
    while time.time() < deadline:
        if not _listener_pids(port):
            return
        time.sleep(0.4)
    raise RuntimeError(f"llama-server did not release port {port}")


def launch_args(context_window: int, model_id: str) -> List[str]:
    spec = model_spec(model_id)
    context_window = normalize_context(context_window)
    args = [
        str(SERVER_EXE),
        "-m", str(spec["path"]),
        "--alias", spec["alias"],
        "--host", "127.0.0.1",
        "--port", "8080",
        "-ngl", "99",
        "-fa", "on",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "-c", str(context_window),
        "-t", "16",
        "--jinja",
    ]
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
    else:
        args.extend([
            "--reasoning", "on",
            "--reasoning-format", "deepseek",
            "--temp", "0.6",
            "--top-p", "0.95",
            "--top-k", "20",
        ])
    return args


def start_llama_server(context_window: int, model_id: Optional[str] = None) -> None:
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
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        popen_kwargs["start_new_session"] = True
    try:
        subprocess.Popen(launch_args(context_window, selected), **popen_kwargs)
    finally:
        log_handle.close()


def wait_for_ready(base_url: str, context_window: int, model_id: str, timeout_sec: int = 240) -> int:
    alias = model_spec(model_id)["alias"]
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        loaded = read_server_context(base_url, timeout=2.0)
        served = read_server_model(base_url, timeout=2.0)
        if loaded == context_window and served == alias:
            return loaded
        time.sleep(1)
    raise TimeoutError(f"llama-server did not load {alias} at context {context_window}")


def sync_opencode(context_window: int, max_tokens: int, model_id: Optional[str] = None) -> None:
    if not OPENCODE_CONFIG.is_file():
        return
    selected = normalize_model(model_id or read_runtime()["model_id"])
    try:
        payload = json.loads(OPENCODE_CONFIG.read_text(encoding="utf-8"))
        provider = payload["providers"]["llamacpp"]
        models = provider.setdefault("models", {})
        output_limit = clamp_max_tokens(max_tokens, context_window)
        for spec in MODELS.values():
            entry = models.setdefault(spec["alias"], {
                "name": spec["label"],
                "capabilities": {"tools": True, "input": ["text", "image", "video"], "output": ["text"]},
                "limit": {},
            })
            entry["name"] = spec["label"]
            entry["capabilities"] = {"tools": True, "input": ["text", "image", "video"], "output": ["text"]}
            entry.setdefault("limit", {})
            entry["limit"]["context"] = int(context_window)
            entry["limit"]["output"] = output_limit
        payload["model"] = f"llamacpp/{MODELS[selected]['alias']}"
        OPENCODE_CONFIG.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return


def _cline_model_entry(spec: Dict[str, Any], context_window: int, max_tokens: int) -> Dict[str, Any]:
    output_limit = clamp_max_tokens(max_tokens, context_window)
    return {
        "id": spec["alias"],
        "name": spec["label"],
        "contextWindow": int(context_window),
        "maxTokens": output_limit,
        "supportsVision": True,
        "supportsAttachments": True,
        "capabilities": ["streaming", "tools", "images"],
        "modalities": {"input": ["text", "image"], "output": ["text"]},
    }


def sync_cline(context_window: int, max_tokens: int, model_id: Optional[str] = None) -> None:
    selected = normalize_model(model_id or read_runtime()["model_id"])
    alias = MODELS[selected]["alias"]
    output_limit = clamp_max_tokens(max_tokens, context_window)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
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
                "baseUrl": LLAMA_BASE_URL,
                "defaultModelId": alias,
                "protocol": "openai-chat",
                "client": "openai-compatible",
                "capabilities": ["streaming", "tools", "vision"],
            },
            "models": {
                spec["alias"]: _cline_model_entry(spec, context_window, max_tokens)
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
                "baseUrl": LLAMA_BASE_URL,
                "apiKey": "local",
                "model": alias,
                "contextWindow": int(context_window),
                "maxTokens": output_limit,
                "capabilities": ["streaming", "tools", "vision"],
            },
            "updatedAt": now,
            "tokenSource": "manual",
        }
        providers_path.write_text(json.dumps(providers_payload, indent=2) + "\n", encoding="utf-8")
    except (OSError, TypeError, json.JSONDecodeError, ValueError):
        return


def _reload(base_url: str, context_window: int, model_id: str, max_tokens: int) -> Dict[str, Any]:
    context_window = normalize_context(context_window)
    model_id = normalize_model(model_id)
    alias = model_spec(model_id)["alias"]
    loaded = read_server_context(base_url)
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


def runtime_status(base_url: str, saved_context: int) -> Dict[str, Any]:
    loaded = read_server_context(base_url)
    runtime = read_runtime()
    spec = model_spec(runtime["model_id"])
    served = read_server_model(base_url) if loaded is not None else None
    modalities = read_modalities(base_url) if loaded is not None else {"vision": False, "video": False, "audio": False}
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
