"""
Which LLM writes a user's content (CORE-23).

Every pipeline step - story ideas, post ideas, drafts, content snippets and Find Your
Voice - used to build its agent from the row with id "default". Now they all ask
resolve_pipeline_llm_id(), which returns the row the user chose in Config Manager, or
"default" when they never chose one or their choice was deleted.

It returns an id, never an agent: agents stay request-scoped (llm.LLM is built per
request from this id), so a choice never leaks between users or requests.

The choice lives in the per-user user_settings table, so it is one user's alone.
"""

import sqlite3
from typing import Optional

from db_crypto import decrypt_or_none
from db_manager import get_db_connection

DEFAULT_LLM_ID = "default"
SETTING_KEY = "pipeline_llm_id"


def _get_setting(cursor, key: str) -> Optional[str]:
    cursor.execute("SELECT value FROM user_settings WHERE key = ?", (key,))
    row = cursor.fetchone()
    return row[0] if row else None


def _llm_row(cursor, llm_id: str):
    cursor.execute("SELECT id, name, APIkey, APIurl FROM llms WHERE id = ?", (llm_id,))
    return cursor.fetchone()


def resolve_pipeline_llm_id() -> str:
    """The id of the LLM row the pipeline should use for the current user.

    Falls back to "default" when nothing is chosen or the chosen row is gone. If
    "default" is gone too, that id is still returned so llm.get_llm() reports its
    usual 404 rather than this silently picking some other row.
    """
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        chosen = _get_setting(cursor, SETTING_KEY)
        if chosen and _llm_row(cursor, chosen):
            return chosen
        return DEFAULT_LLM_ID
    finally:
        conn.close()


def get_selection() -> dict:
    """What Config Manager shows: the row in use, and whether the choice was lost.

    The API key itself is never returned - only whether one is set.
    """
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        chosen = _get_setting(cursor, SETTING_KEY)
        chosen_missing = bool(chosen) and not _llm_row(cursor, chosen)
        in_use = chosen if chosen and not chosen_missing else DEFAULT_LLM_ID
        row = _llm_row(cursor, in_use)
        return {
            "llm_id": in_use,
            "name": row[1] if row else None,
            "has_key": bool(row and (decrypt_or_none(row[2]) or "").strip()),
            "is_local_server": bool(row and (row[3] or "").strip()),
            "exists": bool(row),
            # The user had chosen a row that has since been deleted.
            "chosen_was_deleted": chosen_missing,
        }
    finally:
        conn.close()


def set_selection(llm_id: str) -> dict:
    """Choose the LLM the pipeline uses. Only ids in the user's own table are allowed."""
    from fastapi import HTTPException

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        if not _llm_row(cursor, llm_id):
            raise HTTPException(status_code=404, detail=f"No LLM configured with id '{llm_id}'")
        cursor.execute(
            "INSERT INTO user_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (SETTING_KEY, llm_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_selection()
