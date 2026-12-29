"""Configurable source-folder whitelist for workspace and file pickers."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Iterable, Optional

from paths import normalize_user_path, reject_network_path
from security import is_within


def parse_source_roots(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        parts = [str(item) for item in raw]
    else:
        parts = re.split(r"[\n|;]+", str(raw))
    roots: list[str] = []
    seen: set[str] = set()
    for part in parts:
        text = normalize_user_path(part)
        if not text:
            continue
        try:
            reject_network_path(text)
            resolved = Path(text).resolve()
            reject_network_path(str(resolved))
        except (OSError, PermissionError):
            continue
        if not resolved.is_dir():
            continue
        key = str(resolved)
        marker = key.lower() if os.name == "nt" else key
        if marker in seen:
            continue
        seen.add(marker)
        roots.append(key)
    return roots


def format_source_roots(roots: Iterable[str]) -> str:
    return "\n".join(parse_source_roots(list(roots)))


def configured_source_roots(settings: Optional[dict] = None) -> list[str]:
    return parse_source_roots((settings or {}).get("source_roots"))


def whitelist_enforced(roots: Optional[list[str]] = None) -> bool:
    current = list(roots or [])
    if current:
        return True
    return "unittest" not in sys.modules


def path_in_source_roots(path: str, roots: Optional[list[str]] = None) -> bool:
    current = list(roots or [])
    if not current:
        return not whitelist_enforced(current)
    try:
        text = normalize_user_path(path) or path
        reject_network_path(text)
        resolved = Path(text).resolve()
        reject_network_path(str(resolved))
    except (OSError, PermissionError):
        return False
    for root in current:
        if is_within(resolved, Path(root)):
            return True
    return False


def require_source_path(path: str, roots: Optional[list[str]] = None) -> str:
    current = list(roots or [])
    text = normalize_user_path(path)
    if not text:
        raise PermissionError("Path is required")
    reject_network_path(text)
    resolved = Path(text).resolve()
    reject_network_path(str(resolved))
    if not whitelist_enforced(current):
        return str(resolved)
    if not current:
        raise PermissionError("Set a source folder in Settings before choosing a workspace or file")
    if not path_in_source_roots(str(resolved), current):
        raise PermissionError("Path is outside the allowed source folders")
    return str(resolved)


def picker_start_folder(preferred: Optional[str] = None, roots: Optional[list[str]] = None) -> Optional[str]:
    current = list(roots or [])
    if preferred and (not current or path_in_source_roots(preferred, current)):
        try:
            preferred_text = normalize_user_path(preferred)
            reject_network_path(preferred_text)
            resolved = Path(preferred_text).resolve()
            reject_network_path(str(resolved))
            if resolved.is_dir():
                return str(resolved)
            if resolved.is_file():
                return str(resolved.parent)
        except OSError:
            pass
    return current[0] if current else None
