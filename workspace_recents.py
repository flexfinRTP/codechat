"""Server-side recent workspace folders for the sidebar."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Iterable, Optional

from paths import data_root, normalize_user_path, reject_network_path

_lock = threading.Lock()
MAX_RECENTS = 40
STATE_NAME = "workspace_state.json"


def workspace_key(path: str) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    windows = os.name == "nt" or (len(text) >= 2 and text[1] == ":") or "\\" in text
    normalized = text.replace("/", "\\") if windows else text.replace("\\", "/")
    normalized = normalized.rstrip("\\/")
    return normalized.lower() if windows else normalized


def folder_name(path: str) -> str:
    text = str(path or "").rstrip("\\/")
    if not text:
        return ""
    return Path(text).name or text


def _state_path() -> Path:
    return data_root() / STATE_NAME


def resolve_existing_dir(path: str) -> Optional[str]:
    try:
        text = normalize_user_path(path) or str(path or "").strip()
        if not text:
            return None
        reject_network_path(text)
        resolved = Path(text).resolve()
        reject_network_path(str(resolved))
        if resolved.is_file():
            resolved = resolved.parent
        if not resolved.is_dir():
            return None
        return str(resolved)
    except (OSError, PermissionError, RuntimeError):
        return None


def folder_exists(path: str) -> bool:
    return resolve_existing_dir(path) is not None


def _empty_state() -> dict:
    return {"last_workspace": "", "recents": [], "closed": []}


def _read_unlocked() -> dict:
    path = _state_path()
    if not path.is_file():
        return _empty_state()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return _empty_state()
    if not isinstance(raw, dict):
        return _empty_state()
    recents = raw.get("recents") if isinstance(raw.get("recents"), list) else []
    closed = raw.get("closed") if isinstance(raw.get("closed"), list) else []
    last = raw.get("last_workspace") if isinstance(raw.get("last_workspace"), str) else ""
    return {
        "last_workspace": last,
        "recents": [str(item) for item in recents if str(item).strip()],
        "closed": [str(item) for item in closed if str(item).strip()],
    }


def _write_unlocked(state: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "last_workspace": state.get("last_workspace") or "",
        "recents": list(state.get("recents") or [])[:MAX_RECENTS],
        "closed": list(state.get("closed") or [])[:MAX_RECENTS],
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


def _dedupe_existing(paths: Iterable[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for item in paths:
        resolved = resolve_existing_dir(item)
        if not resolved:
            continue
        key = workspace_key(resolved)
        if not key or key in seen:
            continue
        seen.add(key)
        ordered.append(resolved)
    return ordered


def _closed_keys(closed: Iterable[str]) -> set[str]:
    return {workspace_key(item) for item in closed if workspace_key(item)}


def snapshot(conversation_paths: Optional[Iterable[str]] = None) -> dict:
    """Return pruned recents, last workspace, closed keys, and folder existence."""
    with _lock:
        state = _read_unlocked()
        closed = _dedupe_keys_keep_missing(state.get("closed") or [])
        closed_keys = _closed_keys(closed)
        recents = [
            path for path in _dedupe_existing(state.get("recents") or [])
            if workspace_key(path) not in closed_keys
        ]
        known_paths = list(conversation_paths or [])
        if not recents:
            for path in known_paths:
                resolved = resolve_existing_dir(path)
                if not resolved:
                    continue
                key = workspace_key(resolved)
                if key in closed_keys:
                    continue
                if any(workspace_key(item) == key for item in recents):
                    continue
                recents.append(resolved)
        recents = recents[:MAX_RECENTS]
        last = resolve_existing_dir(state.get("last_workspace") or "") or ""
        if last and workspace_key(last) in closed_keys:
            last = recents[0] if recents else ""
        exists = {}
        for path in list(recents) + list(known_paths) + ([last] if last else []) + list(state.get("recents") or []):
            key = workspace_key(path)
            if not key:
                continue
            exists[key] = folder_exists(path)
        pruned = {
            "last_workspace": last,
            "recents": recents,
            "closed": closed,
        }
        if pruned != {
            "last_workspace": state.get("last_workspace") or "",
            "recents": state.get("recents") or [],
            "closed": state.get("closed") or [],
        }:
            _write_unlocked(pruned)
        return {
            "last_workspace": last,
            "recents": recents,
            "closed": [workspace_key(item) for item in closed],
            "exists": exists,
        }


def _dedupe_keys_keep_missing(paths: Iterable[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for item in paths:
        key = workspace_key(item)
        if not key or key in seen:
            continue
        seen.add(key)
        ordered.append(str(item))
    return ordered[:MAX_RECENTS]


def remember(path: str, conversation_paths: Optional[Iterable[str]] = None) -> dict:
    resolved = resolve_existing_dir(path)
    if not resolved:
        raise FileNotFoundError("Directory not found")
    key = workspace_key(resolved)
    with _lock:
        state = _read_unlocked()
        recents = [resolved] + [
            item for item in _dedupe_existing(state.get("recents") or [])
            if workspace_key(item) != key
        ]
        closed = [
            item for item in (state.get("closed") or [])
            if workspace_key(item) != key
        ]
        _write_unlocked({
            "last_workspace": resolved,
            "recents": recents[:MAX_RECENTS],
            "closed": closed,
        })
    return snapshot(conversation_paths)


def remove(path: str, conversation_paths: Optional[Iterable[str]] = None) -> dict:
    key = workspace_key(path)
    if not key:
        return snapshot(conversation_paths)
    with _lock:
        state = _read_unlocked()
        recents = [
            item for item in _dedupe_existing(state.get("recents") or [])
            if workspace_key(item) != key
        ]
        closed = [str(path)] + [
            item for item in (state.get("closed") or [])
            if workspace_key(item) != key
        ]
        last = state.get("last_workspace") or ""
        if workspace_key(last) == key:
            last = recents[0] if recents else ""
        _write_unlocked({
            "last_workspace": last,
            "recents": recents,
            "closed": closed[:MAX_RECENTS],
        })
    return snapshot(conversation_paths)


def clear_last(conversation_paths: Optional[Iterable[str]] = None) -> dict:
    with _lock:
        state = _read_unlocked()
        state["last_workspace"] = ""
        _write_unlocked(state)
    return snapshot(conversation_paths)


def set_last(path: str, conversation_paths: Optional[Iterable[str]] = None) -> dict:
    if not path:
        return clear_last(conversation_paths)
    return remember(path, conversation_paths)
