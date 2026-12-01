"""
Which LLM writes a user's content (CORE-23, extended by CORE-53).

Every pipeline step - story ideas, post ideas, drafts, content snippets and Find Your
Voice - used to build its agent from the row with id "default". Now they all ask
resolve_pipeline_llm_id(), which returns, in order:

1. the LLM the user chose in Config Manager, if it still exists: a row in their own
   `llms` table, or an LLM offered by a declared provider plugin (`plugin:<name>/<model>`);
2. otherwise, an automatic default: the first provider plugin declared with
   `default_when_ready: true` that says it is ready and accepts this user
   (plugins/llm_provider.py). This is never stored, so it follows the provider's
   readiness both ways: it stops applying the moment the provider stops being ready,
   and comes back when it is;
3. otherwise "default".

It returns an id, never an agent: agents stay request-scoped (llm.LLM is built per
request from this id), so a choice never leaks between users or requests.

The choice lives in the per-user user_settings table, so it is one user's alone.
"""

import sqlite3
from typing import Optional

from db_crypto import decrypt_or_none
from db_manager import get_current_user, get_db_connection
from plugins import llm_provider

DEFAULT_LLM_ID = "default"
SETTING_KEY = "pipeline_llm_id"


def _get_setting(cursor, key: str) -> Optional[str]:
    cursor.execute("SELECT value FROM user_settings WHERE key = ?", (key,))
    row = cursor.fetchone()
    return row[0] if row else None


def _llm_row(cursor, llm_id: str):
    cursor.execute("SELECT id, name, APIkey, APIurl FROM llms WHERE id = ?", (llm_id,))
    return cursor.fetchone()


def _exists(cursor, llm_id: str) -> bool:
    """Whether a chosen id still names something. A provider LLM counts while its
    provider is declared, even if it isn't ready right now: the choice stays, and
    generation explains why it can't run, rather than quietly switching models."""
    if llm_provider.is_provider_id(llm_id):
        return llm_provider.is_declared(llm_id)
    return bool(_llm_row(cursor, llm_id))


def resolve_pipeline_llm_id() -> str:
    """The id of the LLM the pipeline should use for the current user.

    Falls back to an automatic provider default, then "default", when nothing is
    chosen or the chosen LLM is gone. If "default" is gone too, that id is still
    returned so llm.get_llm() reports its usual 404 rather than this silently picking
    some other row.
    """
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        chosen = _get_setting(cursor, SETTING_KEY)
        if chosen and _exists(cursor, chosen):
            return chosen
    finally:
        conn.close()
    return llm_provider.automatic_default(get_current_user()) or DEFAULT_LLM_ID


def get_selection() -> dict:
    """What Config Manager shows: the LLM in use, and whether a choice or default was lost.

    The API key itself is never returned - only whether one is set.
    """
    user_id = get_current_user()
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        chosen = _get_setting(cursor, SETTING_KEY)
        chosen_missing = bool(chosen) and not _exists(cursor, chosen)
        explicit = chosen if chosen and not chosen_missing else None
        automatic = None if explicit else llm_provider.automatic_default(user_id)
        in_use = explicit or automatic or DEFAULT_LLM_ID

        if llm_provider.is_provider_id(in_use):
            described = llm_provider.describe(in_use, user_id) or {}
            parsed = llm_provider.parse_llm_id(in_use) or (None, None)
            return {
                "llm_id": in_use,
                "name": described.get("name") or in_use,
                "has_key": True,          # a provider needs no key in App Aftercare
                "is_local_server": False,
                "exists": True,
                "chosen_was_deleted": chosen_missing,
                "provided_by": parsed[0],
                "auto_selected": automatic is not None,
                "provider_message": "",
            }

        row = _llm_row(cursor, in_use)
        return {
            "llm_id": in_use,
            "name": row[1] if row else None,
            "has_key": bool(row and (decrypt_or_none(row[2]) or "").strip()),
            "is_local_server": bool(row and (row[3] or "").strip()),
            "exists": bool(row),
            # The user had chosen a row that has since been deleted.
            "chosen_was_deleted": chosen_missing,
            "provided_by": None,
            "auto_selected": False,
            # Why a provider that would be the automatic default isn't in use.
            "provider_message": "" if explicit else llm_provider.unavailable_default_message(user_id),
        }
    finally:
        conn.close()


def set_selection(llm_id: str) -> dict:
    """Choose the LLM the pipeline uses.

    Allowed: ids in the user's own `llms` table, and provider LLMs that the provider
    currently offers this user.
    """
    from fastapi import HTTPException

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        if llm_provider.is_provider_id(llm_id):
            if not llm_provider.is_offered(llm_id, get_current_user()):
                raise HTTPException(status_code=404, detail=f"No LLM configured with id '{llm_id}'")
        elif not _llm_row(cursor, llm_id):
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
