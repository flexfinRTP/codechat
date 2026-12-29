"""PIN pairing and device cookies for the phone chat server."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from phone.paths import phone_root

COOKIE_NAME = "codechat_phone"
PIN_LENGTH = 6
MAX_FAILURES = 8
LOCK_SECONDS = 60
PBKDF_ROUNDS = 120_000


def _auth_path() -> Path:
    return phone_root() / "auth.json"


def _pin_path() -> Path:
    return phone_root() / "pin.txt"


def _hash_secret(secret: str, salt: str) -> str:
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        secret.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF_ROUNDS,
    )
    return digest.hex()


def _read() -> Dict[str, Any]:
    path = _auth_path()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write(payload: Dict[str, Any]) -> None:
    path = _auth_path()
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def current_pin() -> str:
    path = _pin_path()
    if path.is_file():
        pin = path.read_text(encoding="utf-8").strip()
        if pin.isdigit() and len(pin) == PIN_LENGTH:
            return pin
    return rotate_pin()


def set_pin(pin: str) -> str:
    offered = "".join(ch for ch in str(pin or "") if ch.isdigit())
    if len(offered) != PIN_LENGTH:
        raise ValueError(f"PIN must be {PIN_LENGTH} digits")
    salt = secrets.token_hex(16)
    payload = _read()
    payload["pin_salt"] = salt
    payload["pin_hash"] = _hash_secret(offered, salt)
    payload.setdefault("devices", [])
    payload["failures"] = 0
    payload["locked_until"] = 0
    _write(payload)
    _pin_path().write_text(offered + "\n", encoding="utf-8")
    return offered


def rotate_pin() -> str:
    pin = f"{secrets.randbelow(10 ** PIN_LENGTH):0{PIN_LENGTH}d}"
    return set_pin(pin)


def ensure_pin() -> str:
    payload = _read()
    if payload.get("pin_hash") and payload.get("pin_salt") and _pin_path().is_file():
        return current_pin()
    return rotate_pin()


def _locked(payload: Dict[str, Any]) -> bool:
    until = float(payload.get("locked_until") or 0)
    return until > time.time()


def verify_pin(pin: str) -> Tuple[bool, str]:
    payload = _read()
    if not payload.get("pin_hash") or not payload.get("pin_salt"):
        ensure_pin()
        payload = _read()
    if _locked(payload):
        wait = int(max(1, float(payload.get("locked_until") or 0) - time.time()))
        return False, f"Too many tries. Wait {wait}s."
    offered = "".join(ch for ch in str(pin or "") if ch.isdigit())
    expected = str(payload.get("pin_hash") or "")
    salt = str(payload.get("pin_salt") or "")
    ok = bool(offered) and hmac.compare_digest(_hash_secret(offered, salt), expected)
    if ok:
        payload["failures"] = 0
        payload["locked_until"] = 0
        _write(payload)
        return True, ""
    failures = int(payload.get("failures") or 0) + 1
    payload["failures"] = failures
    if failures >= MAX_FAILURES:
        payload["locked_until"] = time.time() + LOCK_SECONDS
        payload["failures"] = 0
    _write(payload)
    return False, "Wrong PIN."


def issue_device() -> str:
    token = secrets.token_urlsafe(32)
    payload = _read()
    devices = list(payload.get("devices") or [])
    devices.append(
        {
            "id": secrets.token_hex(8),
            "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "created": int(time.time()),
        }
    )
    payload["devices"] = devices[-20:]
    _write(payload)
    return token


def device_ok(token: Optional[str]) -> bool:
    raw = (token or "").strip()
    if not raw:
        return False
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    payload = _read()
    for device in payload.get("devices") or []:
        stored = str((device or {}).get("token_hash") or "")
        if stored and hmac.compare_digest(stored, digest):
            return True
    return False


def revoke_all_devices() -> None:
    payload = _read()
    payload["devices"] = []
    _write(payload)
