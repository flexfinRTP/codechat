"""Token counting against llama-server with a labeled UTF-8 fallback."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Dict, Iterable, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

from policy import ChatPolicy, MODE_PRIVATE, PolicyError

_counts: Dict[Tuple[str, str], int] = {}
_down_until: Dict[str, float] = {}
_policy_var: ContextVar[Optional[ChatPolicy]] = ContextVar("codechat_token_policy", default=None)


def server_root(base_url: str) -> str:
    parsed = urlparse(base_url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    return root.rstrip("/")


def current_token_policy() -> ChatPolicy:
    policy = _policy_var.get()
    if policy is not None:
        return policy
    return ChatPolicy(mode=MODE_PRIVATE)


@contextmanager
def using_token_policy(policy: Optional[ChatPolicy]) -> Iterator[None]:
    token = _policy_var.set(policy)
    try:
        yield
    finally:
        _policy_var.reset(token)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text.encode("utf-8")) + 2) // 3)


def count_tokens(
    text: str,
    base_url: str,
    timeout: float = 8.0,
    policy: Optional[ChatPolicy] = None,
) -> Tuple[int, str]:
    """Return (count, source) where source is 'server' or 'estimate'."""
    payload = text or ""
    root = server_root(base_url)
    # History trimming re-measures the same messages many times, so reuse counts
    # and stop retrying a server that just failed to connect.
    if (root, payload) in _counts:
        return _counts[(root, payload)], "server"
    if time.monotonic() < _down_until.get(root, 0):
        return estimate_tokens(payload), "estimate"
    bound = policy if policy is not None else current_token_policy()
    try:
        from netguard import request as guarded_request

        connect_timeout = min(0.4, float(timeout) if not isinstance(timeout, tuple) else float(timeout[0]))
        read_timeout = timeout[1] if isinstance(timeout, tuple) else timeout
        response = guarded_request(
            "POST",
            f"{root}/tokenize",
            bound,
            json={"content": payload},
            timeout=(connect_timeout, read_timeout),
        )
        if response.ok:
            data = response.json()
            tokens = data.get("tokens")
            count = len(tokens) if isinstance(tokens, list) else data.get("count")
            if isinstance(count, int):
                if len(_counts) >= 2000:
                    _counts.clear()
                _counts[(root, payload)] = count
                return count, "server"
    except PolicyError:
        return estimate_tokens(payload), "estimate"
    except Exception as exc:
        name = type(exc).__name__
        if name in {"ConnectionError", "ConnectTimeout", "Timeout", "ReadTimeout", "RequestException"} or "connect" in str(exc).lower():
            _down_until[root] = time.monotonic() + 10
    return estimate_tokens(payload), "estimate"


def count_many(parts: Iterable[str], base_url: str, policy: Optional[ChatPolicy] = None) -> Tuple[int, str]:
    total = 0
    source = "server"
    for part in parts:
        count, part_source = count_tokens(part, base_url, policy=policy)
        total += count
        if part_source != "server":
            source = "estimate"
    return total, source


IMAGE_MAX_TOKENS = 2116
VIDEO_FPS = 4.0
VIDEO_MAX_FRAMES = 8


def media_part_tokens(part: dict) -> int:
    kind = part.get("type")
    if kind == "image_url":
        return IMAGE_MAX_TOKENS
    if kind in ("video_url", "input_video"):
        frames = part.get("frames") or VIDEO_MAX_FRAMES
        try:
            frames = max(1, min(VIDEO_MAX_FRAMES, int(frames)))
        except (TypeError, ValueError):
            frames = VIDEO_MAX_FRAMES
        return frames * IMAGE_MAX_TOKENS
    return 0


def media_tokens(message: dict) -> int:
    content = message.get("content", "")
    if not isinstance(content, list):
        return 0
    total = 0
    for part in content:
        if isinstance(part, dict):
            total += media_part_tokens(part)
    return total


def message_text(message: dict) -> str:
    content = message.get("content", "")
    if isinstance(content, list):
        chunks: List[str] = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    chunks.append(part.get("text") or "")
            elif isinstance(part, str):
                chunks.append(part)
        text = "\n".join(chunks)
    else:
        text = str(content or "")
    tool_calls = message.get("tool_calls")
    if tool_calls:
        text = (text + "\n" + json.dumps(tool_calls, ensure_ascii=False)).strip()
    return text
