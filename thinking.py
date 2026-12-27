"""Extract model reasoning from tagged text and OpenAI-style message fields."""

from __future__ import annotations

import re
from typing import Any, Tuple

THINK_BLOCK = re.compile(r"<think>([\s\S]*?)</think>", re.IGNORECASE)
THINK_OPEN = re.compile(r"<think>([\s\S]*)$", re.IGNORECASE)
THINK_CLOSE = re.compile(r"</think>", re.IGNORECASE)
THINK_TAG = re.compile(r"</?think>", re.IGNORECASE)


def split_thinking(text: str) -> Tuple[str, str]:
    if not text:
        return "", ""
    thoughts = [match.group(1).strip() for match in THINK_BLOCK.finditer(text) if match.group(1).strip()]
    visible = THINK_BLOCK.sub("", text)
    # Qwen-style templates prefill <think>, so the stream can start mid-thought
    # and only emit the closing tag.
    if THINK_CLOSE.search(visible) and not re.search(r"<think>", visible, re.IGNORECASE):
        parts = THINK_CLOSE.split(visible)
        for leftover in parts[:-1]:
            cleaned = leftover.strip()
            if cleaned:
                thoughts.append(cleaned)
        visible = parts[-1]
    open_match = THINK_OPEN.search(visible)
    if open_match:
        leftover = open_match.group(1).strip()
        if leftover:
            thoughts.append(leftover)
        visible = THINK_OPEN.sub("", visible)
    visible = THINK_TAG.sub("", visible)
    return visible.strip(), "\n\n".join(thoughts).strip()


def extract_message_thinking(message: Any) -> Tuple[str, str]:
    content = getattr(message, "content", None)
    reasoning = getattr(message, "reasoning_content", None) or getattr(message, "reasoning", None)
    if isinstance(message, dict):
        content = message.get("content", content)
        reasoning = message.get("reasoning_content") or message.get("reasoning") or reasoning

    if isinstance(content, list):
        texts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                texts.append(part.get("text") or "")
            elif isinstance(part, str):
                texts.append(part)
        content = "".join(texts)

    visible, tagged = split_thinking(content or "")
    reasoning_text = (reasoning or "").strip() if isinstance(reasoning, str) else ""
    thinking = "\n\n".join(part for part in (reasoning_text, tagged) if part)
    return visible, thinking
