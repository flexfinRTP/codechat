"""Chat-only streaming against the local llama-server. No tools."""

from __future__ import annotations

import json
import os
import socket
import threading
from typing import Any, Dict, Generator, List

from openai import OpenAI

from attachments import build_user_content, hydrate_attachment, public_attachment
from database import ConversationDatabase
from phone.store import phone_messages, require_phone_conversation
from runtime_control import (
    detect_video,
    detect_vision,
    is_reloading,
    local_base_url,
    read_runtime,
    read_server_model,
    runtime_status,
    verify_local_server,
)
from settings_store import SettingsStore
from thinking import split_thinking

SYSTEM_PROMPT = (
    "You are CodeChat on a phone. Answer clearly and help with everyday questions, "
    "writing, photos, and conversation. You cannot use tools, open folders, edit files, "
    "or run commands. If a photo is attached, look at it and answer about it. "
    "Keep replies easy to read on a small screen unless the user asks for detail."
)

_cancel_lock = threading.Lock()
_cancel_flags: Dict[int, threading.Event] = {}
_busy = threading.Lock()


def phone_settings(db: ConversationDatabase) -> Dict[str, Any]:
    store = SettingsStore(db)
    settings = store.load()
    runtime = read_runtime()
    settings["base_url"] = local_base_url()
    settings["api_key"] = "local"
    settings["model"] = runtime.get("model_id") or settings.get("model")
    settings["vision_mode"] = settings.get("vision_mode") or "auto"
    return settings


def pc_name() -> str:
    raw = (os.environ.get("COMPUTERNAME") or socket.gethostname() or "PC").strip()
    name = raw.split(".")[0].strip()
    return name or "PC"


def model_status(db: ConversationDatabase) -> Dict[str, Any]:
    settings = phone_settings(db)
    status = runtime_status(settings["base_url"], settings.get("context_window") or 16384)
    ok, detail = verify_local_server()
    status["ok"] = bool(ok and status.get("server_ready"))
    status["detail"] = "" if status["ok"] else detail
    status["reloading"] = bool(status.get("reloading") or is_reloading())
    served = read_server_model(settings["base_url"])
    if served:
        status["model"] = served
    else:
        status["model"] = settings["model"]
    status["pc_name"] = pc_name()
    return status


def _client(settings: Dict[str, Any]) -> OpenAI:
    return OpenAI(
        base_url=settings["base_url"],
        api_key="local",
        timeout=3600.0,
    )


def _history_for_model(
    db: ConversationDatabase,
    conversation_id: int,
    vision_enabled: bool,
    video_enabled: bool,
) -> List[Dict[str, Any]]:
    messages: List[Dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for item in phone_messages(db, conversation_id):
        role = item["role"]
        if role == "assistant":
            messages.append({"role": "assistant", "content": item.get("content") or ""})
            continue
        records = []
        for public in item.get("attachments") or []:
            try:
                records.append(hydrate_attachment(public))
            except (FileNotFoundError, OSError, ValueError):
                continue
        prompt = item.get("transcript") or item.get("content") or ""
        content = build_user_content(prompt, records, vision_enabled, video_enabled)
        messages.append({"role": "user", "content": content})
    return messages


def cancel_event(conversation_id: int) -> threading.Event:
    with _cancel_lock:
        event = _cancel_flags.get(conversation_id)
        if event is None:
            event = threading.Event()
            _cancel_flags[conversation_id] = event
        return event


def request_stop(conversation_id: int) -> None:
    cancel_event(conversation_id).set()


def _sse(event: Dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def stream_phone_chat(
    db: ConversationDatabase,
    conversation_id: int,
    prompt: str,
    attachments: List[Dict[str, Any]],
    *,
    voice: bool = False,
    transcript: str = "",
) -> Generator[str, None, None]:
    require_phone_conversation(db, conversation_id)
    if is_reloading():
        yield _sse({"type": "error", "error": "The model is reloading. Try again in a moment."})
        return
    ok, detail = verify_local_server()
    if not ok:
        yield _sse({"type": "error", "error": detail})
        return

    settings = phone_settings(db)
    vision_enabled = detect_vision(settings)
    video_enabled = detect_video(settings)
    user_text = (transcript or prompt or "").strip()
    display = user_text
    if attachments and not display:
        display = "Photo" if all(item.get("kind") == "image" for item in attachments) else "Attachment"

    records = []
    stored = []
    for item in attachments:
        record = item if item.get("data_url") or item.get("path") else hydrate_attachment(item)
        records.append(record)
        stored.append(public_attachment(record) if record.get("path") else item)

    db.add_message(
        conversation_id,
        "user",
        display,
        metadata={
            "attachments": stored,
            "voice": voice,
            "transcript": transcript or "",
            "channel": "phone",
        },
    )

    history = _history_for_model(db, conversation_id, vision_enabled, video_enabled)
    # The last user turn was stored as display text; rebuild it with media parts.
    if history and history[-1]["role"] == "user":
        history[-1]["content"] = build_user_content(
            user_text,
            records,
            vision_enabled,
            video_enabled,
        )

    flag = cancel_event(conversation_id)
    flag.clear()
    acquired = _busy.acquire(timeout=0.1)
    if not acquired:
        yield _sse({"type": "status", "message": "Waiting for the model…"})
        _busy.acquire()
    try:
        yield _sse({"type": "status", "message": "Thinking…"})
        client = _client(settings)
        stream = client.chat.completions.create(
            model=settings["model"],
            messages=history,
            max_tokens=min(int(settings.get("max_tokens") or 2048), 4096),
            temperature=float(settings.get("temperature") or 0.7),
            stream=True,
        )
        raw_parts: List[str] = []
        thinking_parts: List[str] = []
        visible = ""
        thinking = ""
        stopped = False
        for chunk in stream:
            if flag.is_set():
                stopped = True
                break
            if not chunk or not getattr(chunk, "choices", None):
                continue
            delta = chunk.choices[0].delta
            piece = getattr(delta, "content", None) or ""
            reason = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None) or ""
            if reason:
                thinking_parts.append(str(reason))
                thinking = "".join(thinking_parts)
                yield _sse({"type": "thinking", "text": thinking})
            if piece:
                raw_parts.append(piece)
                visible, tagged = split_thinking("".join(raw_parts))
                if tagged:
                    thinking = tagged
                    yield _sse({"type": "thinking", "text": thinking})
                yield _sse({"type": "token", "text": visible})
        visible, tagged = split_thinking("".join(raw_parts))
        if tagged:
            thinking = tagged
        if not visible and not stopped:
            visible = "".join(raw_parts).strip()
        db.add_message(
            conversation_id,
            "assistant",
            visible,
            metadata={"thinking": thinking, "stopped": stopped, "channel": "phone"},
        )
        yield _sse(
            {
                "type": "done",
                "text": visible,
                "thinking": thinking,
                "stopped": stopped,
                "conversation_id": conversation_id,
            }
        )
    except Exception as exc:
        yield _sse({"type": "error", "error": str(exc)})
    finally:
        _busy.release()
        flag.clear()
