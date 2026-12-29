"""Token counting against llama-server with a labeled UTF-8 fallback."""

from __future__ import annotations

import json
import math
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


def cheap_tokens(text: str) -> int:
    """Conservative local count used only to choose what to drop."""
    if not text:
        return 0
    utf8 = len(text.encode("utf-8"))
    return max(estimate_tokens(text), (utf8 + 1) // 2)


PACK_SEP = "\n\n\x1e\n\n"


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
    return count_packed(parts, base_url, policy=policy)


def count_packed(
    parts: Iterable[str],
    base_url: str,
    timeout: float = 8.0,
    policy: Optional[ChatPolicy] = None,
) -> Tuple[int, str]:
    """Tokenize one joined pack. A per-part fudge covers BPE merges at the separators."""
    blobs = [part or "" for part in parts]
    if not blobs:
        return 0, "server"
    joined = PACK_SEP.join(blobs)
    count, source = count_tokens(joined, base_url, timeout=timeout, policy=policy)
    if source != "server":
        count = sum(cheap_tokens(part) for part in blobs)
    return count + len(blobs), source


IMAGE_MAX_TOKENS = 2116
IMAGE_MIN_TOKENS = 1024
IMAGE_PATCH = 28
VIDEO_FPS = 4.0
VIDEO_MAX_FRAMES = 8


def _part_size(part: dict) -> Tuple[int, int]:
    width = part.get("width")
    height = part.get("height")
    nested = part.get("image_url") if isinstance(part.get("image_url"), dict) else None
    if nested:
        width = width or nested.get("width")
        height = height or nested.get("height")
    nested_video = part.get("video_url") if isinstance(part.get("video_url"), dict) else None
    if nested_video:
        width = width or nested_video.get("width")
        height = height or nested_video.get("height")
    try:
        return int(width or 0), int(height or 0)
    except (TypeError, ValueError):
        return 0, 0


def vision_tokens_for_size(width: int, height: int, unknown: int = IMAGE_MAX_TOKENS) -> int:
    if width > 0 and height > 0:
        patches = math.ceil(width / IMAGE_PATCH) * math.ceil(height / IMAGE_PATCH)
        return max(IMAGE_MIN_TOKENS, min(IMAGE_MAX_TOKENS, patches))
    return unknown


def media_part_tokens(part: dict) -> int:
    kind = part.get("type")
    width, height = _part_size(part)
    if kind == "image_url":
        return vision_tokens_for_size(width, height, IMAGE_MAX_TOKENS)
    if kind in ("video_url", "input_video"):
        frames = part.get("frames") or VIDEO_MAX_FRAMES
        try:
            frames = max(1, min(VIDEO_MAX_FRAMES, int(frames)))
        except (TypeError, ValueError):
            frames = VIDEO_MAX_FRAMES
        return frames * vision_tokens_for_size(width, height, IMAGE_MAX_TOKENS)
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
    if message.get("tool_call_id"):
        text = (text + "\n" + str(message.get("tool_call_id"))).strip()
    if message.get("name"):
        text = (text + "\n" + str(message.get("name"))).strip()
    return text


def message_blob(message: dict) -> str:
    return message_text(message)
