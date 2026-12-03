from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import PROJECT_ROOT, Settings


def get_chat_history_db_path(
    db_path: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Resolve the persistent SQLite database path for saved chat sessions."""
    if db_path is not None:
        return Path(db_path)
    env_path = (os.getenv("MWI_CHAT_HISTORY_DB") or os.getenv("CHAT_HISTORY_DB") or "").strip()
    if env_path:
        return Path(env_path)
    base_dir = settings.data_dir if settings is not None else (PROJECT_ROOT / "data")
    return base_dir / "chat_history.db"


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chats (
            chat_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            messages_json TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chats_updated ON chats (updated_at_utc DESC)"
    )
    return conn


def save_chat_session(
    chat_id: str,
    title: str,
    messages: list[dict[str, Any]],
    db_path: Path | None = None,
    settings: Settings | None = None,
    max_chats: int = 30,
) -> None:
    """Insert or update a conversation and prune oldest entries past max_chats."""
    clean_id = str(chat_id or "").strip()
    if not clean_id or not messages:
        return
    clean_title = str(title or "Untitled chat").strip() or "Untitled chat"
    now_utc = datetime.now(timezone.utc).isoformat()
    payload = json.dumps(messages, ensure_ascii=False, default=str)

    path = get_chat_history_db_path(db_path=db_path, settings=settings)
    with _connect(path) as conn:
        conn.execute(
            """
            INSERT INTO chats (chat_id, title, messages_json, created_at_utc, updated_at_utc)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = excluded.title,
                messages_json = excluded.messages_json,
                updated_at_utc = excluded.updated_at_utc
            """,
            (clean_id, clean_title, payload, now_utc, now_utc),
        )
        if max_chats > 0:
            conn.execute(
                """
                DELETE FROM chats
                WHERE chat_id NOT IN (
                    SELECT chat_id FROM chats ORDER BY updated_at_utc DESC LIMIT ?
                )
                """,
                (max_chats,),
            )
        conn.commit()


def _row_to_entry(row: sqlite3.Row) -> dict[str, Any] | None:
    try:
        msgs = json.loads(row["messages_json"])
    except Exception:
        msgs = []
    if not isinstance(msgs, list):
        msgs = []
    return {
        "id": str(row["chat_id"]),
        "title": str(row["title"]),
        "messages": msgs,
        "created_at_utc": str(row["created_at_utc"]),
        "updated_at_utc": str(row["updated_at_utc"]),
    }


def load_recent_chats(
    limit: int = 20,
    db_path: Path | None = None,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Return persisted chat sessions ordered from most recently updated to oldest."""
    path = get_chat_history_db_path(db_path=db_path, settings=settings)
    if not path.exists():
        return []
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT chat_id, title, messages_json, created_at_utc, updated_at_utc "
            "FROM chats ORDER BY updated_at_utc DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_entry(row)
        if item is not None:
            out.append(item)
    return out


def load_chat_session(
    chat_id: str,
    db_path: Path | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Fetch a single persisted chat session by chat_id."""
    clean_id = str(chat_id or "").strip()
    if not clean_id:
        return None
    path = get_chat_history_db_path(db_path=db_path, settings=settings)
    if not path.exists():
        return None
    with _connect(path) as conn:
        row = conn.execute(
            "SELECT chat_id, title, messages_json, created_at_utc, updated_at_utc "
            "FROM chats WHERE chat_id = ?",
            (clean_id,),
        ).fetchone()
    return _row_to_entry(row) if row is not None else None


def delete_chat_session(
    chat_id: str,
    db_path: Path | None = None,
    settings: Settings | None = None,
) -> bool:
    """Delete one persisted chat session, returning True if a row was removed."""
    clean_id = str(chat_id or "").strip()
    if not clean_id:
        return False
    path = get_chat_history_db_path(db_path=db_path, settings=settings)
    if not path.exists():
        return False
    with _connect(path) as conn:
        cur = conn.execute("DELETE FROM chats WHERE chat_id = ?", (clean_id,))
        conn.commit()
        return cur.rowcount > 0


def clear_all_chats(
    db_path: Path | None = None,
    settings: Settings | None = None,
) -> int:
    """Delete every saved chat session, returning the number of deleted sessions."""
    path = get_chat_history_db_path(db_path=db_path, settings=settings)
    if not path.exists():
        return 0
    with _connect(path) as conn:
        cur = conn.execute("DELETE FROM chats")
        conn.commit()
        return int(cur.rowcount or 0)
