"""Starred post ideas and recently worked-on ones: the user's working list (CORE-44).

A star is the user's own marker for "I'm working on this one". It is shown on the idea
cards, on the Hot List and under it in the sidebar, and returned to an assistant by "Catch me
up" over MCP.

Why a table of its own rather than a flag inside idea_data: Web saves a project's ideas
by sending its whole in-session list to save_project_brainstorm_ideas(), which deletes
every idea row and re-inserts it. A flag inside idea_data would be overwritten by any
list loaded before the star was set - by another browser tab, or by an assistant
starring an idea over MCP. Here the replace-all save only ever *removes* stars, for
ideas that are no longer in the list (prune_missing), and never needs to know about them
otherwise.

"Recent" is draft activity only - a query_history row for the item (a draft generated,
a re-prompt, a save in the Content Editor). Ideas' create_datetime can't be used: the
replace-all save restamps every idea with "now", so after any Web save every idea would
look new.

Everything here is per-user: get_db_connection() opens the current user's file, so there
is no cross-user "recent" to get wrong.
"""

import os
import sqlite3
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import HTTPException

from db_manager import get_db_connection

DEFAULT_RECENT_LIMIT = 5
MAX_RECENT_LIMIT = 20
# The starred list is uncapped in storage; what one response carries is capped.
MAX_STARRED_RETURNED = 50


def _ensure_tables(cursor) -> None:
    """Create item_stars, and the two tables it joins against if they don't exist yet.

    The idea and history tables are owned by project_brainstorming_ideas.py and
    persist_history.py, which create them lazily the same way; repeating their exact
    definitions here only ever matters for an account that has never had an idea.
    """
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS item_stars (
            project_id TEXT NOT NULL,
            item_id    TEXT NOT NULL,
            starred_at TEXT NOT NULL,
            PRIMARY KEY (project_id, item_id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS project_brainstorm_ideas (
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            idea_data TEXT NOT NULL,
            create_datetime TEXT NOT NULL,
            PRIMARY KEY (project_id, id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS query_history (
            id TEXT PRIMARY KEY,
            project_id TEXT,
            item_id TEXT,
            channel_id TEXT,
            prompt_id TEXT,
            content TEXT,
            fields TEXT,
            llm TEXT,
            prompt_template TEXT,
            query TEXT,
            response TEXT,
            panel_fractions TEXT,
            rag_on_off BOOLEAN,
            raw_output TEXT,
            query_datetime TEXT
        )
    """)


def recent_limit_default() -> int:
    """AFTERCARE_RECENT_ITEMS_LIMIT, clamped to 1..MAX_RECENT_LIMIT; 5 when unset or invalid."""
    try:
        value = int(os.environ.get("AFTERCARE_RECENT_ITEMS_LIMIT", "").strip() or DEFAULT_RECENT_LIMIT)
    except ValueError:
        return DEFAULT_RECENT_LIMIT
    return clamp_recent_limit(value)


def clamp_recent_limit(value: int) -> int:
    return max(1, min(MAX_RECENT_LIMIT, int(value)))


def set_star(project_id: str, item_id: str, starred: bool) -> Dict:
    """Star or unstar one idea. Idempotent. 404 if the idea isn't in this user's project."""
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        _ensure_tables(cursor)
        cursor.execute(
            "SELECT 1 FROM project_brainstorm_ideas WHERE project_id = ? AND id = ?",
            (project_id, item_id),
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="No idea with that id.")

        if starred:
            # INSERT OR IGNORE keeps the original starred_at when it is already starred,
            # so starring twice doesn't move it to the top of the list.
            cursor.execute(
                "INSERT OR IGNORE INTO item_stars (project_id, item_id, starred_at) VALUES (?, ?, ?)",
                (project_id, item_id, datetime.now().isoformat()),
            )
        else:
            cursor.execute(
                "DELETE FROM item_stars WHERE project_id = ? AND item_id = ?",
                (project_id, item_id),
            )
        conn.commit()

        cursor.execute(
            "SELECT starred_at FROM item_stars WHERE project_id = ? AND item_id = ?",
            (project_id, item_id),
        )
        row = cursor.fetchone()
        return {"starred": row is not None, "starred_at": row[0] if row else None}
    finally:
        conn.close()


def starred_ids(project_id: str) -> Dict[str, str]:
    """{item_id: starred_at} for one project - the read-time overlay for the idea cards."""
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        _ensure_tables(cursor)
        cursor.execute(
            "SELECT item_id, starred_at FROM item_stars WHERE project_id = ?", (project_id,)
        )
        return {item_id: starred_at for item_id, starred_at in cursor.fetchall()}
    finally:
        conn.close()


def prune_missing(cursor, project_id: str, kept_ids: List[str]) -> None:
    """Drop the stars of ideas no longer in a project, inside the caller's transaction.

    Called by the replace-all save, which is how Web deletes an idea, clears a project
    and replaces it on regenerate. The idea list is small (tens), so one NOT IN with
    bound parameters is fine.
    """
    _ensure_tables(cursor)
    if kept_ids:
        placeholders = ",".join("?" for _ in kept_ids)
        cursor.execute(
            f"DELETE FROM item_stars WHERE project_id = ? AND item_id NOT IN ({placeholders})",
            (project_id, *kept_ids),
        )
    else:
        cursor.execute("DELETE FROM item_stars WHERE project_id = ?", (project_id,))


def delete_star(cursor, project_id: str, item_id: str) -> None:
    """Drop one idea's star, inside the caller's transaction (single-idea delete)."""
    _ensure_tables(cursor)
    cursor.execute(
        "DELETE FROM item_stars WHERE project_id = ? AND item_id = ?", (project_id, item_id)
    )


def _project_names(cursor) -> Dict[str, str]:
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='projects'")
    if not cursor.fetchone():
        return {}
    cursor.execute("SELECT id, name FROM projects")
    return {pid: name for pid, name in cursor.fetchall()}


def _idea_fields(idea_json: str) -> Dict:
    import json
    try:
        data = json.loads(idea_json) if idea_json else {}
    except json.JSONDecodeError:
        data = {}
    return data if isinstance(data, dict) else {}


def working_items(recent_limit: Optional[int] = None) -> Dict[str, object]:
    """The user's working list: starred ideas, then recently worked-on ones.

    Both lists only ever contain ideas that still exist (joined against
    project_brainstorm_ideas), so a leftover star or history row for a deleted idea is
    never returned. `recent` leaves out starred ideas so the two don't repeat.
    """
    limit = recent_limit_default() if recent_limit is None else clamp_recent_limit(recent_limit)
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        _ensure_tables(cursor)
        names = _project_names(cursor)

        # Last draft activity per item, for both lists.
        cursor.execute("""
            SELECT project_id, item_id, MAX(query_datetime) AS last_activity,
                   SUM(CASE WHEN raw_output IS NOT NULL AND raw_output != '' THEN 1 ELSE 0 END) AS drafts
            FROM query_history
            WHERE item_id IS NOT NULL AND item_id != ''
            GROUP BY project_id, item_id
        """)
        activity = {(p, i): (last, drafts) for p, i, last, drafts in cursor.fetchall()}

        def entry(project_id, item_id, idea_json, starred_at):
            idea = _idea_fields(idea_json)
            last, drafts = activity.get((project_id, item_id), (None, 0))
            return {
                "project_id": project_id,
                "project_name": names.get(project_id, project_id),
                "idea_id": item_id,
                "title": idea.get("title") or "Untitled idea",
                "platform": idea.get("platform") or "",
                "has_draft": bool(drafts),
                "starred_at": starred_at,
                "last_activity_at": last,
            }

        cursor.execute("""
            SELECT s.project_id, s.item_id, i.idea_data, s.starred_at
            FROM item_stars s
            JOIN project_brainstorm_ideas i ON i.project_id = s.project_id AND i.id = s.item_id
            ORDER BY s.starred_at DESC
        """)
        starred_rows = cursor.fetchall()
        starred = [entry(*row) for row in starred_rows[:MAX_STARRED_RETURNED]]
        starred_keys = {(row[0], row[1]) for row in starred_rows}

        ideas_by_key = {}
        if activity:
            cursor.execute("SELECT project_id, id, idea_data FROM project_brainstorm_ideas")
            ideas_by_key = {(p, i): data for p, i, data in cursor.fetchall()}

        recent_keys = sorted(
            (key for key in activity
             if key in ideas_by_key and key not in starred_keys and activity[key][0]),
            key=lambda key: activity[key][0],
            reverse=True,
        )[:limit]
        recent = [entry(p, i, ideas_by_key[(p, i)], None) for p, i in recent_keys]

        return {
            "starred": starred,
            "recent": recent,
            "truncated": len(starred_rows) > MAX_STARRED_RETURNED,
        }
    except sqlite3.Error as e:
        print(f"[ERROR] Reading the working list: {e}")
        raise HTTPException(status_code=500, detail="Could not load your working list.")
    finally:
        conn.close()
