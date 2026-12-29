"""Runtime LLM and harness settings with env defaults and SQLite overrides."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from typing import Any, Dict

from database import ConversationDatabase
from runtime_control import local_base_url

DEFAULTS = {
    "base_url": os.getenv("LLM_BASE_URL") or os.getenv("OLLAMA_BASE_URL") or local_base_url(),
    "model": os.getenv("LLM_MODEL") or os.getenv("OLLAMA_MODEL", "ornith-uncensored"),
    "api_key": os.getenv("LLM_API_KEY", "local"),
    "max_tokens": int(os.getenv("LLM_MAX_TOKENS", "8192")),
    "temperature": float(os.getenv("LLM_TEMPERATURE", "0.7")),
    "context_window": int(os.getenv("LLM_CONTEXT_WINDOW", "16384")),
    "max_tool_rounds": int(os.getenv("LLM_MAX_TOOL_ROUNDS", "40")),
    "command_timeout_sec": int(os.getenv("COMMAND_TIMEOUT_SEC", "60")),
    "vision_mode": os.getenv("LLM_VISION_MODE", "auto"),
    "show_thinking": os.getenv("SHOW_THINKING", "1") in ("1", "true", "True"),
    "searxng_url": os.getenv("SEARXNG_URL", ""),
    "max_tool_schema_tokens": int(os.getenv("MAX_TOOL_SCHEMA_TOKENS", "2048")),
    "source_roots": os.getenv("CODECHAT_SOURCE_ROOTS", ""),
}

SETTING_KEYS = tuple(DEFAULTS.keys())


def _coerce(key: str, value: Any) -> Any:
    default = DEFAULTS[key]
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, int) and not isinstance(default, bool):
        return int(value)
    if isinstance(default, float):
        return float(value)
    return str(value).strip()


class SettingsStore:
    def __init__(self, db: ConversationDatabase):
        self.db = db
        self._ensure_table()

    def _ensure_table(self) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

    def load(self) -> Dict[str, Any]:
        settings = deepcopy(DEFAULTS)
        with self.db.get_connection() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        for row in rows:
            key = row["key"]
            if key not in DEFAULTS:
                continue
            try:
                settings[key] = _coerce(key, json.loads(row["value"]))
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        if settings["vision_mode"] not in ("auto", "on", "off"):
            settings["vision_mode"] = "auto"
        settings["context_window"] = max(1024, settings["context_window"])
        settings["max_tokens"] = max(1, min(settings["max_tokens"], max(256, settings["context_window"] - 512)))
        if settings["max_tool_rounds"] == 12:
            settings["max_tool_rounds"] = 40
        settings["max_tool_rounds"] = max(1, min(settings["max_tool_rounds"], 80))
        settings["command_timeout_sec"] = max(5, min(settings["command_timeout_sec"], 600))
        settings["temperature"] = min(2.0, max(0.0, settings["temperature"]))
        settings["searxng_url"] = str(settings.get("searxng_url") or "").strip()
        settings["max_tool_schema_tokens"] = max(256, min(int(settings.get("max_tool_schema_tokens") or 2048), 8192))
        settings["source_roots"] = str(settings.get("source_roots") or "").strip()
        return settings

    def save(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        current = self.load()
        with self.db.get_connection() as conn:
            for key, value in updates.items():
                if key not in DEFAULTS or value is None:
                    continue
                if value == "" and key not in {"searxng_url", "source_roots"}:
                    continue
                coerced = _coerce(key, value)
                current[key] = coerced
                conn.execute(
                    "INSERT INTO app_settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(coerced)),
                )
        return self.load()

    def public_dict(self) -> Dict[str, Any]:
        settings = self.load()
        public = dict(settings)
        public["api_key_set"] = bool(settings.get("api_key"))
        public["api_key"] = ""
        return public
