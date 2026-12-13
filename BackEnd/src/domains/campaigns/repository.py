"""D2 persistence: projects, post_ideas, idea_list_versions, idea_stars and idea_snippets
(migration 3, aftercare_platform/db/migrations.py). The only module that writes SQL for
them, and of project_data (the project survey, one row per project).

Every change to a project's idea list runs in one BEGIN IMMEDIATE transaction that
checks the list version, changes the rows, renumbers positions (which also sets each
idea's role) and bumps the version. So two clients can't interleave a check and a
write, and a stale If-Match is refused before anything changes.
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Dict, Iterator, List, Optional, Tuple

from db_manager import get_db_connection
from domains.campaigns.model import PostIdea, problem, role_for

_IDEA_COLUMNS = ("id, project_id, position, title, description, content_type, channel_id, goal, "
                 "role, origin, created_at, updated_at")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _connect() -> sqlite3.Connection:
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _transaction() -> Iterator[sqlite3.Cursor]:
    conn = _connect()
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn.cursor()
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def _idea(row) -> PostIdea:
    return PostIdea(**{k: row[k] for k in row.keys()})


# ---- projects ------------------------------------------------------------------------

def list_projects(archived: Optional[bool]) -> List[dict]:
    """In creation order. archived None = all, True = archived only, False = active only."""
    sql = "SELECT id, name, create_datetime, replace_datetime, archived_at, voice_id FROM projects"
    if archived is True:
        sql += " WHERE archived_at IS NOT NULL"
    elif archived is False:
        sql += " WHERE archived_at IS NULL"
    conn = _connect()
    try:
        rows = conn.execute(sql + " ORDER BY create_datetime ASC, rowid ASC").fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_project(project_id: str) -> Optional[dict]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, name, create_datetime, replace_datetime, archived_at, voice_id FROM projects WHERE id = ?",
            (project_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def insert_project(project_id: str, name: str) -> dict:
    stamp = now()
    try:
        with _transaction() as cur:
            cur.execute("INSERT INTO projects (id, name, parent, create_datetime, replace_datetime) "
                        "VALUES (?, ?, NULL, ?, ?)", (project_id, name, stamp, stamp))
    except sqlite3.IntegrityError:
        raise problem(409, "project_exists", "A project with that id already exists.")
    return {"id": project_id, "name": name, "create_datetime": stamp,
            "replace_datetime": stamp, "archived_at": None, "voice_id": None}


def update_project(project_id: str, **fields) -> bool:
    """Set name, archived_at and/or voice_id (None clears the last two). False if there
    is no such project."""
    allowed = {k: v for k, v in fields.items() if k in ("name", "archived_at", "voice_id")}
    sets = ", ".join(f"{k} = ?" for k in allowed)
    with _transaction() as cur:
        cur.execute(f"UPDATE projects SET {sets}, replace_datetime = ? WHERE id = ?",
                    (*allowed.values(), now(), project_id))
        return cur.rowcount > 0


def delete_project(project_id: str) -> bool:
    """The project and everything that belongs to it, in one transaction: its survey,
    ideas, list version, stars, snippets and drafts."""
    from domains.drafting import public as drafting
    with _transaction() as cur:
        cur.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        if cur.rowcount == 0:
            return False
        for table, column in (("project_data", "id"), ("post_ideas", "project_id"), ("idea_list_versions", "project_id"),
                              ("idea_stars", "project_id"), ("idea_snippets", "project_id")):
            cur.execute(f"DELETE FROM {table} WHERE {column} = ?", (project_id,))
        drafting.delete_for_project(cur, project_id)
        return True


# ---- the idea list ---------------------------------------------------------------------

def _version(cur, project_id: str) -> int:
    row = cur.execute("SELECT version FROM idea_list_versions WHERE project_id = ?",
                      (project_id,)).fetchone()
    return int(row[0]) if row else 0


def _check_version(cur, project_id: str, expected: Optional[int]) -> None:
    current = _version(cur, project_id)
    if expected is not None and expected != current:
        raise problem(412, "version_mismatch",
                      "The idea list changed since you loaded it. Reload it and try again.",
                      current_version=str(current), version=str(current))


def _renumber_and_bump(cur, project_id: str, order: List[str]) -> int:
    stamp = now()
    for index, idea_id in enumerate(order, start=1):
        cur.execute("UPDATE post_ideas SET position = ?, role = ? WHERE project_id = ? AND id = ? "
                    "AND (position != ? OR role != ?)",
                    (index, role_for(index), project_id, idea_id, index, role_for(index)))
    version = _version(cur, project_id) + 1
    cur.execute("INSERT INTO idea_list_versions (project_id, version) VALUES (?, ?) "
                "ON CONFLICT(project_id) DO UPDATE SET version = excluded.version",
                (project_id, version))
    cur.execute("UPDATE projects SET replace_datetime = ? WHERE id = ?", (stamp, project_id))
    return version


def _order(cur, project_id: str) -> List[str]:
    return [r[0] for r in cur.execute(
        "SELECT id FROM post_ideas WHERE project_id = ? ORDER BY position ASC, rowid ASC",
        (project_id,)).fetchall()]


def list_ideas(project_id: str) -> Tuple[List[PostIdea], int]:
    conn = _connect()
    try:
        rows = conn.execute(f"SELECT {_IDEA_COLUMNS} FROM post_ideas WHERE project_id = ? "
                            "ORDER BY position ASC, rowid ASC", (project_id,)).fetchall()
        version = _version(conn.cursor(), project_id)
    finally:
        conn.close()
    return [_idea(r) for r in rows], version


def all_ideas() -> Dict[Tuple[str, str], PostIdea]:
    """Every idea of the user's, keyed by (project_id, id): for the working list."""
    conn = _connect()
    try:
        rows = conn.execute(f"SELECT {_IDEA_COLUMNS} FROM post_ideas").fetchall()
    finally:
        conn.close()
    return {(r["project_id"], r["id"]): _idea(r) for r in rows}


def insert_idea(idea: PostIdea, position: Optional[int], expected: Optional[int]) -> int:
    """Add one idea at `position` (1-based; None or past the end = last). Returns the new
    list version. 409 if an idea with that id is already in the project."""
    with _transaction() as cur:
        _check_version(cur, idea.project_id, expected)
        order = _order(cur, idea.project_id)
        if idea.id in order:
            raise problem(409, "idea_exists", "This project already has an idea with that id.")
        stamp = now()
        cur.execute(f"INSERT INTO post_ideas ({_IDEA_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (idea.id, idea.project_id, len(order) + 1, idea.title, idea.description,
                     idea.content_type, idea.channel_id, idea.goal, role_for(len(order) + 1),
                     idea.origin, stamp, stamp))
        index = len(order) if position is None else max(0, min(position - 1, len(order)))
        order.insert(index, idea.id)
        return _renumber_and_bump(cur, idea.project_id, order)


def update_idea(project_id: str, idea_id: str, fields: dict, expected: Optional[int]) -> int:
    allowed = {k: v for k, v in fields.items()
               if k in ("title", "description", "content_type", "channel_id", "goal")}
    with _transaction() as cur:
        _check_version(cur, project_id, expected)
        if allowed:
            sets = ", ".join(f"{k} = ?" for k in allowed)
            cur.execute(f"UPDATE post_ideas SET {sets}, updated_at = ? WHERE project_id = ? AND id = ?",
                        (*allowed.values(), now(), project_id, idea_id))
            if cur.rowcount == 0:
                raise problem(404, "idea_not_found", "No post idea with that id in this project.")
        return _renumber_and_bump(cur, project_id, _order(cur, project_id))


def delete_idea(project_id: str, idea_id: str, expected: Optional[int]) -> int:
    """The idea, its star and its snippets (BR-IDEA-05, BR-SNIP-01). Its drafts are kept
    in history, as they always were; nothing lists them once the idea is gone."""
    with _transaction() as cur:
        _check_version(cur, project_id, expected)
        cur.execute("DELETE FROM post_ideas WHERE project_id = ? AND id = ?", (project_id, idea_id))
        if cur.rowcount == 0:
            raise problem(404, "idea_not_found", "No post idea with that id in this project.")
        cur.execute("DELETE FROM idea_stars WHERE project_id = ? AND idea_id = ?", (project_id, idea_id))
        cur.execute("DELETE FROM idea_snippets WHERE project_id = ? AND idea_id = ?", (project_id, idea_id))
        return _renumber_and_bump(cur, project_id, _order(cur, project_id))


def replace_ideas(project_id: str, ideas: List[PostIdea], expected: Optional[int]) -> int:
    """Generate's replace (BR-IDEA-04): the old ideas, stars and snippets go, the new
    ideas come in, in one transaction. Drafts of the old ideas stay in history."""
    with _transaction() as cur:
        _check_version(cur, project_id, expected)
        for table in ("post_ideas", "idea_stars", "idea_snippets"):
            cur.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
        stamp = now()
        for index, idea in enumerate(ideas, start=1):
            cur.execute(f"INSERT INTO post_ideas ({_IDEA_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (idea.id, project_id, index, idea.title, idea.description, idea.content_type,
                         idea.channel_id, idea.goal, role_for(index), idea.origin, stamp, stamp))
        return _renumber_and_bump(cur, project_id, [i.id for i in ideas])


def ideas_using_channel(channel_id: str) -> int:
    conn = _connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM post_ideas WHERE channel_id = ?",
                            (channel_id,)).fetchone()[0]
    finally:
        conn.close()


def reassign_channel(from_id: str, to_id: str) -> int:
    """Move every idea on channel `from_id` to `to_id` in one transaction, bumping each
    affected project's list version (their lists changed). Returns how many moved."""
    with _transaction() as cur:
        projects = [r[0] for r in cur.execute(
            "SELECT DISTINCT project_id FROM post_ideas WHERE channel_id = ?", (from_id,)).fetchall()]
        moved = cur.execute("UPDATE post_ideas SET channel_id = ?, updated_at = ? WHERE channel_id = ?",
                            (to_id, now(), from_id)).rowcount
        for project_id in projects:
            _renumber_and_bump(cur, project_id, _order(cur, project_id))
    return moved


# ---- stars -----------------------------------------------------------------------------

def set_star(project_id: str, idea_id: str, starred: bool) -> Optional[str]:
    """Star or unstar; returns starred_at (kept from the first star) or None."""
    with _transaction() as cur:
        if not cur.execute("SELECT 1 FROM post_ideas WHERE project_id = ? AND id = ?",
                           (project_id, idea_id)).fetchone():
            raise problem(404, "idea_not_found", "No post idea with that id in this project.")
        if starred:
            cur.execute("INSERT OR IGNORE INTO idea_stars (project_id, idea_id, starred_at) VALUES (?, ?, ?)",
                        (project_id, idea_id, now()))
        else:
            cur.execute("DELETE FROM idea_stars WHERE project_id = ? AND idea_id = ?", (project_id, idea_id))
        row = cur.execute("SELECT starred_at FROM idea_stars WHERE project_id = ? AND idea_id = ?",
                          (project_id, idea_id)).fetchone()
        return row[0] if row else None


def stars(project_id: Optional[str] = None) -> Dict[Tuple[str, str], str]:
    """{(project_id, idea_id): starred_at}, for live ideas only, newest star first."""
    sql = ("SELECT s.project_id, s.idea_id, s.starred_at FROM idea_stars s "
           "JOIN post_ideas i ON i.project_id = s.project_id AND i.id = s.idea_id")
    params: tuple = ()
    if project_id is not None:
        sql += " WHERE s.project_id = ?"
        params = (project_id,)
    conn = _connect()
    try:
        rows = conn.execute(sql + " ORDER BY s.starred_at DESC", params).fetchall()
    finally:
        conn.close()
    return {(r[0], r[1]): r[2] for r in rows}


# ---- snippets --------------------------------------------------------------------------

def insert_snippet(snippet_id: str, project_id: str, idea_id: str, prompt: str, response: str) -> dict:
    stamp = now()
    with _transaction() as cur:
        cur.execute("INSERT INTO idea_snippets (id, project_id, idea_id, prompt, response, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (snippet_id, project_id, idea_id, prompt, response, stamp))
    return {"id": snippet_id, "prompt": prompt, "response": response, "created_at": stamp}


def list_snippets(project_id: str, idea_id: str) -> List[dict]:
    conn = _connect()
    try:
        rows = conn.execute("SELECT id, prompt, response, created_at FROM idea_snippets "
                            "WHERE project_id = ? AND idea_id = ? ORDER BY created_at DESC, rowid DESC",
                            (project_id, idea_id)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ---- project_data: the project survey ---------------------------------------------------

def save_project_data(project_id: str, survey_type: str, survey_data: dict,
                      question_set: Optional[str] = None) -> dict:
    """Store a project's survey (replacing it), keeping its first create time.
    {success, message}; a database error is logged, never shown (L-15)."""
    import json
    stamp = datetime.now().isoformat()
    try:
        conn = _connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO project_data "
                "(id, survey_type, survey_data, question_set, update_datetime, create_datetime) "
                "VALUES (?, ?, ?, ?, ?, COALESCE((SELECT create_datetime FROM project_data WHERE id = ?), ?))",
                (project_id, survey_type, json.dumps(survey_data), question_set, stamp, project_id, stamp))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        print(f"[ERROR] saving the survey of project {project_id} failed: {type(e).__name__}")
        return {"success": False, "message": "Couldn't save the survey."}
    return {"success": True, "message": "Project data saved successfully"}


def get_project_data(project_id: str) -> dict:
    """{id, survey_type, survey_data (decoded), question_set, create_datetime,
    update_datetime}, or {} when the project has no survey row."""
    import json
    try:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT id, survey_type, survey_data, question_set, create_datetime, update_datetime "
                "FROM project_data WHERE id = ?", (project_id,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as e:
        print(f"[ERROR] reading the survey of project {project_id} failed: {type(e).__name__}")
        return {}
    if row is None:
        return {}
    data = dict(row)
    try:
        data["survey_data"] = json.loads(data["survey_data"]) if data["survey_data"] else {}
    except json.JSONDecodeError:
        data["survey_data"] = {}
    return data
