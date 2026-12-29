"""Read llama-server /slots so the UI can show live prompt prefill."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import requests

from runtime_control import local_base_url
from tokens import server_root

_last_sample: Dict[str, float] = {"at": 0.0, "processed": 0.0}


def fetch_slots(base_url: Optional[str] = None, timeout: float = 0.6) -> Optional[List[dict]]:
    """Return slot records, or None when /slots is unavailable."""
    try:
        root = server_root(base_url or local_base_url())
        response = requests.get(f"{root}/slots", timeout=timeout)
        if not response.ok:
            return None
        payload = response.json()
    except (requests.RequestException, ValueError, TypeError, OSError):
        return None
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("slots", "value"):
            records = payload.get(key)
            if isinstance(records, list):
                return [item for item in records if isinstance(item, dict)]
    return None


def slot_decoded(slot: Optional[dict]) -> int:
    if not slot:
        return 0
    nxt = slot.get("next_token") or []
    if isinstance(nxt, list) and nxt and isinstance(nxt[0], dict):
        return int(nxt[0].get("n_decoded") or 0)
    return int(slot.get("n_decoded") or 0)


def prompt_progress(slot: dict) -> tuple[int, int, int]:
    """Return processed prompt tokens, prompt size, and cached prefix length."""
    total = int(slot.get("n_prompt_tokens") or 0)
    processed = int(slot.get("n_prompt_tokens_processed") or 0)
    cached = int(slot.get("n_prompt_tokens_cache") or 0)
    done = cached + processed
    if total > 0:
        done = min(total, done)
    return done, total, cached


def processing_slot(slots: Optional[List[dict]]) -> Optional[dict]:
    if not slots:
        return None
    busy = [slot for slot in slots if slot.get("is_processing")]
    if not busy:
        return None
    prefilling = [slot for slot in busy if slot_is_prefilling(slot)]
    pool = prefilling or busy
    return max(
        pool,
        key=lambda slot: (
            int(slot.get("n_prompt_tokens") or 0),
            prompt_progress(slot)[0],
        ),
    )


def slot_is_prefilling(slot: Optional[dict]) -> bool:
    """True while llama-server is still reading the prompt, before decode starts."""
    if not slot or not slot.get("is_processing"):
        return False
    if slot_decoded(slot) > 0:
        return False
    total = int(slot.get("n_prompt_tokens") or 0)
    return total > 0


def _prompt_tps(processed: int) -> float:
    now = time.monotonic()
    previous_at = _last_sample["at"]
    previous_processed = _last_sample["processed"]
    _last_sample["at"] = now
    _last_sample["processed"] = float(processed)
    elapsed = now - previous_at
    if previous_at <= 0 or elapsed <= 0:
        return 0.0
    delta = processed - previous_processed
    if delta < 0:
        return 0.0
    return round(delta / elapsed, 1)


def prefill_status_from_slot(slot: dict) -> Dict[str, Any]:
    done, total, cached = prompt_progress(slot)
    return {
        "type": "status",
        "phase": "prefill",
        "message": f"Reading prompt {done}/{total}",
        "prompt_tokens": total,
        "prompt_processed": done,
        "prompt_cached": cached,
        "prompt_tps": _prompt_tps(done),
    }


def reading_prompt_status(seconds: int) -> Dict[str, Any]:
    return {
        "type": "status",
        "phase": "prefill",
        "message": f"Reading prompt ({int(seconds)}s)",
    }


def model_wait_status(
    seconds: int,
    tokens_started: bool,
    base_url: Optional[str] = None,
    first_timeout: float = 300.0,
    slots: Optional[List[dict]] = None,
) -> Dict[str, Any]:
    """Status while the model is silent. Never reports 'quiet' during prefill."""
    records = slots if slots is not None else fetch_slots(base_url)
    slot = processing_slot(records)
    prefilling = slot_is_prefilling(slot)
    approaching = (not tokens_started) and seconds >= max(15, int(first_timeout) - 15)
    if tokens_started:
        return {
            "type": "status",
            "phase": "waiting",
            "message": f"Waiting on the model ({int(seconds)}s quiet)",
        }
    if prefilling and slot is not None:
        return prefill_status_from_slot(slot)
    if approaching:
        return {
            "type": "status",
            "phase": "waiting",
            "message": f"Waiting on the model ({int(seconds)}s quiet)",
        }
    if slot is not None:
        done, total, cached = prompt_progress(slot)
        if total > 0:
            return {
                "type": "status",
                "phase": "prefill",
                "message": f"Reading prompt {done}/{total}",
                "prompt_tokens": total,
                "prompt_processed": done,
                "prompt_cached": cached,
                "prompt_tps": _prompt_tps(done),
            }
    return reading_prompt_status(seconds)
