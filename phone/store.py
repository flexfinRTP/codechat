"""Phone-only conversation access on top of the shared CodeChat database."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from database import ConversationDatabase
from phone import CHANNEL


def conversation_channel(db: ConversationDatabase, conversation_id: int) -> str:
    metadata = db.get_conversation_metadata(conversation_id)
    channel = metadata.get("channel")
    if isinstance(channel, str) and channel.strip():
        return channel.strip().lower()
    return "desktop"


def is_phone_conversation(db: ConversationDatabase, conversation_id: int) -> bool:
    if db.get_conversation_name(conversation_id) is None:
        return False
    return conversation_channel(db, conversation_id) == CHANNEL


def require_phone_conversation(db: ConversationDatabase, conversation_id: int) -> None:
    if not is_phone_conversation(db, conversation_id):
        raise KeyError("Phone chat not found")


def create_phone_conversation(db: ConversationDatabase, name: str = "New chat") -> int:
    title = (name or "New chat").strip() or "New chat"
    if len(title) > 100:
        title = title[:97] + "..."
    return db.create_conversation(
        title,
        metadata={"mode": "private", "channel": CHANNEL, "source": "phone"},
    )


def list_phone_conversations(db: ConversationDatabase, limit: int = 100) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with db.get_connection() as conn:
        fetched = conn.execute(
            """
            SELECT id, name, created_at, last_updated, metadata
            FROM conversations
            WHERE is_deleted = 0
            ORDER BY last_updated DESC
            """
        ).fetchall()
    for row in fetched:
        try:
            metadata = json.loads(row["metadata"] or "{}")
        except json.JSONDecodeError:
            metadata = {}
        if not isinstance(metadata, dict) or metadata.get("channel") != CHANNEL:
            continue
        rows.append(
            {
                "id": row["id"],
                "name": row["name"],
                "created_at": row["created_at"],
                "last_updated": row["last_updated"],
                "mode": "private",
                "channel": CHANNEL,
            }
        )
        if len(rows) >= limit:
            break
    return rows


def phone_messages(db: ConversationDatabase, conversation_id: int) -> List[Dict[str, Any]]:
    require_phone_conversation(db, conversation_id)
    messages = []
    for item in db.get_conversation_messages(conversation_id):
        if item.get("role") not in ("user", "assistant"):
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        messages.append(
            {
                "role": item["role"],
                "content": item.get("content") or "",
                "timestamp": item.get("timestamp"),
                "attachments": metadata.get("attachments") or [],
                "thinking": metadata.get("thinking") or "",
                "voice": bool(metadata.get("voice")),
                "transcript": metadata.get("transcript") or "",
            }
        )
    return messages


def rename_phone_conversation(db: ConversationDatabase, conversation_id: int, name: str) -> bool:
    require_phone_conversation(db, conversation_id)
    title = (name or "").strip()
    if not title:
        raise ValueError("Name is required")
    if len(title) > 100:
        title = title[:97] + "..."
    return db.rename_conversation(conversation_id, title)


def delete_phone_conversation(db: ConversationDatabase, conversation_id: int) -> bool:
    require_phone_conversation(db, conversation_id)
    return db.delete_conversation(conversation_id)


def maybe_autotitle(db: ConversationDatabase, conversation_id: int, prompt: str) -> None:
    name = db.get_conversation_name(conversation_id) or ""
    if name not in {"New chat", "New Conversation", "New Chat"}:
        return
    title = " ".join((prompt or "").split())
    if not title:
        return
    if len(title) > 42:
        title = title[:39] + "..."
    db.rename_conversation(conversation_id, title)


def attachment_belongs_to_phone(db: ConversationDatabase, upload_id: str) -> bool:
    wanted = (upload_id or "").strip()
    if not wanted:
        return False
    for conv in list_phone_conversations(db, limit=500):
        for message in db.get_conversation_messages(conv["id"]):
            metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
            for item in metadata.get("attachments") or []:
                if str(item.get("id") or "") == wanted:
                    return True
    return False
