"""Token counting against llama-server with a labeled UTF-8 fallback."""

from __future__ import annotations

import json
from typing import Iterable, List, Tuple
from urllib.parse import urlparse

import requests


def server_root(base_url: str) -> str:
    parsed = urlparse(base_url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    return root.rstrip("/")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text.encode("utf-8")) + 2) // 3)


def count_tokens(text: str, base_url: str, timeout: float = 8.0) -> Tuple[int, str]:
    """Return (count, source) where source is 'server' or 'estimate'."""
    payload = text or ""
    try:
        response = requests.post(
            f"{server_root(base_url)}/tokenize",
            json={"content": payload},
            timeout=timeout,
        )
        if response.ok:
            data = response.json()
            tokens = data.get("tokens")
            if isinstance(tokens, list):
                return len(tokens), "server"
            if isinstance(data.get("count"), int):
                return int(data["count"]), "server"
    except (requests.RequestException, ValueError, TypeError):
        pass
    return estimate_tokens(payload), "estimate"


def count_many(parts: Iterable[str], base_url: str) -> Tuple[int, str]:
    total = 0
    source = "server"
    for part in parts:
        count, part_source = count_tokens(part, base_url)
        total += count
        if part_source != "server":
            source = "estimate"
    return total, source


def message_text(message: dict) -> str:
    content = message.get("content", "")
    if isinstance(content, list):
        chunks: List[str] = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    chunks.append(part.get("text") or "")
                elif part.get("type") == "image_url":
                    chunks.append("[image]")
                elif part.get("type") in ("video_url", "input_video"):
                    chunks.append("[video]")
            elif isinstance(part, str):
                chunks.append(part)
        text = "\n".join(chunks)
    else:
        text = str(content or "")
    tool_calls = message.get("tool_calls")
    if tool_calls:
        text = (text + "\n" + json.dumps(tool_calls, ensure_ascii=False)).strip()
    return text
