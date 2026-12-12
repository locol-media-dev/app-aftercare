"""D5 persistence: the voices table (migration 1). The only module that writes SQL for it."""
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from db_manager import get_db_connection

_COLUMNS = "id, name, voice_prompt, created_at, updated_at"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _connect() -> sqlite3.Connection:
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    return conn


def list_voices() -> List[dict]:
    conn = _connect()
    try:
        return [dict(r) for r in conn.execute(
            f"SELECT {_COLUMNS} FROM voices ORDER BY updated_at DESC, name").fetchall()]
    finally:
        conn.close()


def get_voice(voice_id: str) -> Optional[dict]:
    conn = _connect()
    try:
        row = conn.execute(f"SELECT {_COLUMNS} FROM voices WHERE id = ?", (voice_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def insert_voice(name: str, prompt: str) -> dict:
    voice_id, stamp = str(uuid.uuid4()), _now()
    conn = _connect()
    try:
        conn.execute("INSERT INTO voices (id, name, voice_prompt, created_at, updated_at) "
                     "VALUES (?, ?, ?, ?, ?)", (voice_id, name, prompt, stamp, stamp))
        conn.commit()
    finally:
        conn.close()
    return get_voice(voice_id)


def update_voice(voice_id: str, name: Optional[str], prompt: Optional[str]) -> bool:
    sets, values = [], []
    if name is not None:
        sets.append("name = ?"); values.append(name)
    if prompt is not None:
        sets.append("voice_prompt = ?"); values.append(prompt)
    sets.append("updated_at = ?"); values.append(_now())
    conn = _connect()
    try:
        cur = conn.execute(f"UPDATE voices SET {', '.join(sets)} WHERE id = ?", (*values, voice_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_voice(voice_id: str) -> bool:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM voices WHERE id = ?", (voice_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
