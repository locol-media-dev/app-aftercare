"""
Channels: where a user's posts go, and how posts there should read (CORE-26).

A channel row carries the knowledge the prompts need about a platform - its content
types and free-text writing guidance - so the brainstorm and drafting prompts can stay
channel-neutral. Guidance is prompt material, not logic: it is only ever sent to the
requesting user's own model call, and rendered in the UI as plain text.

Validation limits live here so the Config Manager routes and the seed loader agree.
"""

import json
import sqlite3
from typing import Optional

from db_manager import get_db_connection

MAX_GUIDANCE_CHARS = 4000
MAX_LENGTH_RANGE = (1, 100000)

# The optional YAML/API fields a channel accepts beyond id, name and tags.
CHANNEL_FIELDS = ("description", "content_types", "guidance", "max_length", "enabled")


def validate_channel_fields(name: Optional[str] = None, guidance: Optional[str] = None,
                            max_length: Optional[int] = None) -> list:
    """Return a list of human-readable problems with these values (empty = valid)."""
    problems = []
    if name is not None and not name.strip():
        problems.append("Name is required.")
    if guidance is not None and len(guidance) > MAX_GUIDANCE_CHARS:
        problems.append(f"Guidance is {len(guidance)} characters; the limit is {MAX_GUIDANCE_CHARS}.")
    # 0 means "no limit" and is stored as NULL.
    if max_length and not (MAX_LENGTH_RANGE[0] <= max_length <= MAX_LENGTH_RANGE[1]):
        problems.append(f"Max length must be between {MAX_LENGTH_RANGE[0]} and {MAX_LENGTH_RANGE[1]}.")
    return problems


def encode_content_types(value) -> Optional[str]:
    """Store content types as a JSON array. Accepts a list or a comma-separated string."""
    if value is None:
        return None
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",")]
    return json.dumps([str(v).strip() for v in value if str(v).strip()])


def _decode_content_types(raw) -> list:
    if not raw:
        return []
    try:
        decoded = json.loads(raw)
        return [str(v) for v in decoded] if isinstance(decoded, list) else []
    except (ValueError, TypeError):
        return []


def _row_to_channel(row, tags) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"] or "",
        "content_types": _decode_content_types(row["content_types"]),
        "guidance": row["guidance"] or "",
        "max_length": row["max_length"],
        "enabled": bool(row["enabled"]) if row["enabled"] is not None else True,
        "tags": tags,
    }


def list_channels(enabled_only: bool = False) -> list:
    """All of the current user's channels, ordered by name, with their tags."""
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        sql = ("SELECT id, name, description, content_types, guidance, max_length, enabled "
               "FROM channels")
        if enabled_only:
            sql += " WHERE COALESCE(enabled, 1) = 1"
        cur.execute(sql + " ORDER BY name COLLATE NOCASE ASC")
        rows = cur.fetchall()
        cur.execute("SELECT channel_id, tag FROM channel_tags ORDER BY id ASC")
        tags = {}
        for tag_row in cur.fetchall():
            tags.setdefault(tag_row["channel_id"], []).append(tag_row["tag"])
        return [_row_to_channel(row, tags.get(row["id"], [])) for row in rows]
    finally:
        conn.close()


def list_enabled() -> list:
    """The channels new ideas may target."""
    return list_channels(enabled_only=True)


def find_channel(name_or_id: str) -> Optional[dict]:
    """A channel by name or id, case-insensitively, enabled or not."""
    wanted = (name_or_id or "").strip().lower()
    if not wanted:
        return None
    for channel in list_channels():
        if channel["name"].lower() == wanted or channel["id"].lower() == wanted:
            return channel
    return None
