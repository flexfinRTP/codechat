"""Phone runtime files live beside CodeChat data, not in the desktop UI."""

from __future__ import annotations

from pathlib import Path

from paths import data_root, resolve_llm_root


def phone_root() -> Path:
    root = data_root() / "phone-data"
    root.mkdir(parents=True, exist_ok=True)
    return root


def cert_dir() -> Path:
    root = phone_root() / "certs"
    root.mkdir(parents=True, exist_ok=True)
    return root


def voice_root() -> Path:
    root = resolve_llm_root() / "voice"
    root.mkdir(parents=True, exist_ok=True)
    return root


def whisper_root() -> Path:
    root = voice_root() / "whisper"
    root.mkdir(parents=True, exist_ok=True)
    return root


def kokoro_root() -> Path:
    root = voice_root() / "kokoro"
    root.mkdir(parents=True, exist_ok=True)
    return root


def package_root() -> Path:
    return Path(__file__).resolve().parent
