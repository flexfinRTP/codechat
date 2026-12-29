"""SQLite helpers for pending changes, checkpoints, and settings tables."""

from __future__ import annotations

import json
from typing import Dict, List, Optional

from database import ConversationDatabase
from patches import make_unified_diff, parse_unified_diff


class HarnessDatabase:
    def __init__(self, db: ConversationDatabase):
        self.db = db
        self.ensure_tables()

    def ensure_tables(self) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id INTEGER NOT NULL,
                    path TEXT NOT NULL,
                    original_content TEXT NOT NULL,
                    proposed_content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS checkpoints (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id INTEGER,
                    path TEXT NOT NULL,
                    previous_content TEXT,
                    new_content TEXT,
                    existed INTEGER NOT NULL DEFAULT 1,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pending_conv ON pending_changes(conversation_id, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_checkpoint_conv ON checkpoints(conversation_id)")

    def stage_change(self, conversation_id: int, path: str, original: str, proposed: str) -> Dict:
        with self.db.get_connection() as conn:
            existing = conn.execute(
                """
                SELECT id FROM pending_changes
                WHERE conversation_id = ? AND path = ? AND status = 'pending'
                """,
                (conversation_id, path),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE pending_changes
                    SET proposed_content = ?, created_at = datetime('now')
                    WHERE id = ?
                    """,
                    (proposed, existing["id"]),
                )
                change_id = existing["id"]
            else:
                cursor = conn.execute(
                    """
                    INSERT INTO pending_changes (conversation_id, path, original_content, proposed_content)
                    VALUES (?, ?, ?, ?)
                    """,
                    (conversation_id, path, original, proposed),
                )
                change_id = cursor.lastrowid
        return self.get_change(change_id)

    def get_change(self, change_id: int) -> Optional[Dict]:
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT * FROM pending_changes WHERE id = ?", (change_id,)).fetchone()
        return self._decorate(dict(row)) if row else None

    def list_pending(self, conversation_id: int, decorate: bool = True) -> List[Dict]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM pending_changes
                WHERE conversation_id = ? AND status = 'pending'
                ORDER BY id ASC
                """,
                (conversation_id,),
            ).fetchall()
        items = [dict(row) for row in rows]
        if not decorate:
            return items
        return [self._decorate(row) for row in items]

    def pending_overlay(self, conversation_id: int) -> Dict[str, str]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT path, proposed_content FROM pending_changes
                WHERE conversation_id = ? AND status = 'pending'
                ORDER BY id ASC
                """,
                (conversation_id,),
            ).fetchall()
        return {row["path"]: row["proposed_content"] for row in rows}

    def set_status(self, change_id: int, status: str) -> None:
        with self.db.get_connection() as conn:
            conn.execute("UPDATE pending_changes SET status = ? WHERE id = ?", (status, change_id))

    def add_checkpoint(self, conversation_id: Optional[int], path: str, previous: Optional[str], new: str, existed: bool) -> int:
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO checkpoints (conversation_id, path, previous_content, new_content, existed)
                VALUES (?, ?, ?, ?, ?)
                """,
                (conversation_id, path, previous, new, 1 if existed else 0),
            )
            return cursor.lastrowid

    def list_checkpoints(self, conversation_id: Optional[int] = None, limit: int = 50) -> List[Dict]:
        if not conversation_id:
            return []
        with self.db.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, conversation_id, path, existed, created_at
                FROM checkpoints WHERE conversation_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (conversation_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_checkpoint(self, checkpoint_id: int) -> Optional[Dict]:
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,)).fetchone()
        return dict(row) if row else None

    def _decorate(self, row: Dict) -> Dict:
        diff = make_unified_diff(row["path"], row["original_content"], row["proposed_content"])
        parsed = parse_unified_diff(diff)
        hunks = parsed[0]["hunks"] if parsed else []
        row["diff"] = diff
        row["hunks"] = [
            {
                "id": index,
                "old_start": hunk["old_start"],
                "old_count": hunk["old_count"],
                "new_start": hunk["new_start"],
                "new_count": hunk["new_count"],
                "lines": hunk["lines"],
                "header": f"@@ -{hunk['old_start']},{hunk['old_count']} +{hunk['new_start']},{hunk['new_count']} @@",
            }
            for index, hunk in enumerate(hunks)
        ]
        return row
