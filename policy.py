"""Chat and install policy for private vs connected operation."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from paths import data_root

MODE_PRIVATE = "private"
MODE_CONNECTED = "connected"

_VALID_MODES = frozenset({MODE_PRIVATE, MODE_CONNECTED})
_INSTALL_NAME = "install.json"


class PolicyError(Exception):
    """Raised when a policy, URL, tool, or install constraint is violated."""


@dataclass(frozen=True)
class InstallProfile:
    local_only: bool
    path: str


@dataclass(frozen=True)
class ChatPolicy:
    mode: str
    local_only_install: bool = False

    def __post_init__(self) -> None:
        mode = self.mode if self.mode in _VALID_MODES else MODE_PRIVATE
        local_only = bool(self.local_only_install)
        if local_only:
            mode = MODE_PRIVATE
        object.__setattr__(self, "mode", mode)
        object.__setattr__(self, "local_only_install", local_only)

    @property
    def is_private(self) -> bool:
        return self.local_only_install or self.mode != MODE_CONNECTED

    @property
    def allows_remote_network(self) -> bool:
        return not self.is_private

    @property
    def allows_web_tools(self) -> bool:
        return not self.is_private

    @property
    def allows_remote_model(self) -> bool:
        return not self.is_private

    @property
    def allows_remote_mcp(self) -> bool:
        return not self.is_private


def _install_path(data_dir: Optional[Union[str, Path]] = None) -> Path:
    root = Path(data_dir) if data_dir is not None else Path(data_root())
    return root / _INSTALL_NAME


def load_install_profile(data_dir: Optional[Union[str, Path]] = None) -> InstallProfile:
    """Read install.json. Missing file => connected-capable. Unreadable/invalid => local-only."""
    path = _install_path(data_dir)
    path_str = str(path)
    if not path.exists():
        return InstallProfile(local_only=False, path=path_str)
    try:
        raw = path.read_text(encoding="utf-8")
        payload = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        return InstallProfile(local_only=True, path=path_str)
    if not isinstance(payload, dict) or "local_only" not in payload:
        return InstallProfile(local_only=True, path=path_str)
    value = payload["local_only"]
    if not isinstance(value, bool):
        return InstallProfile(local_only=True, path=path_str)
    return InstallProfile(local_only=value, path=path_str)


def write_install_profile(
    local_only: bool,
    data_dir: Optional[Union[str, Path]] = None,
    *,
    force: bool = False,
) -> InstallProfile:
    """Write install.json. Intended for the installer CLI only.

    Once local_only is true, writing false is refused unless force=True.
    """
    if not isinstance(local_only, bool):
        raise PolicyError("local_only must be a boolean")
    path = _install_path(data_dir)
    current = load_install_profile(data_dir)
    if current.local_only and not local_only and not force:
        raise PolicyError(
            "This install is local-only; refusing to disable local_only without force=True"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"local_only": local_only}, indent=2) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise PolicyError(f"Could not write install profile: {exc}") from exc
    return InstallProfile(local_only=local_only, path=str(path))


def _normalize_mode(value: Any) -> str:
    if isinstance(value, str) and value.strip().lower() == MODE_CONNECTED:
        return MODE_CONNECTED
    return MODE_PRIVATE


def policy_for(
    metadata: Optional[Mapping[str, Any]],
    profile: InstallProfile,
) -> ChatPolicy:
    if profile is None:
        profile = load_install_profile()
    if profile.local_only:
        return ChatPolicy(mode=MODE_PRIVATE, local_only_install=True)
    mode = MODE_PRIVATE
    if isinstance(metadata, Mapping):
        mode = _normalize_mode(metadata.get("mode"))
    return ChatPolicy(mode=mode, local_only_install=False)


def resolve_new_chat_mode(
    requested: Optional[str],
    profile: InstallProfile,
) -> str:
    if profile is None:
        profile = load_install_profile()
    if profile.local_only:
        return MODE_PRIVATE
    if isinstance(requested, str) and requested.strip().lower() == MODE_CONNECTED:
        return MODE_CONNECTED
    return MODE_PRIVATE


def stricter(a: ChatPolicy, b: ChatPolicy) -> ChatPolicy:
    local_only = bool(a.local_only_install or b.local_only_install)
    if local_only or a.is_private or b.is_private:
        return ChatPolicy(mode=MODE_PRIVATE, local_only_install=local_only)
    return ChatPolicy(mode=MODE_CONNECTED, local_only_install=False)
