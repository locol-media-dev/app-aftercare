"""D3 persistence: the per-user draft_versions table (created by migration 2,
aftercare_platform/db/migrations.py). The only module that writes SQL for drafts."""
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from db_manager import get_db_connection
from domains.drafting.model import DraftVersion

_COLUMNS = ("id, project_id, idea_id, channel_id, origin, html, delta_json, template_id, "
            "llm_id, voice_id, instruction, created_at")


def _now() -> str:
    # Microseconds, so two versions in one second still order; rowid breaks exact ties.
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _row(row) -> DraftVersion:
    try:
        delta = json.loads(row["delta_json"] or "[]")
    except ValueError:
        delta = []
    return DraftVersion(
        id=row["id"], project_id=row["project_id"], idea_id=row["idea_id"],
        channel_id=row["channel_id"] or "", origin=row["origin"], html=row["html"] or "",
        delta=delta if isinstance(delta, list) else [], template_id=row["template_id"],
        llm_id=row["llm_id"], voice_id=row["voice_id"], instruction=row["instruction"],
        created_at=row["created_at"],
    )


def _connect() -> sqlite3.Connection:
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    return conn


def insert(version: DraftVersion) -> DraftVersion:
    version.id = version.id or str(uuid.uuid4())
    version.created_at = version.created_at or _now()
    conn = _connect()
    try:
        conn.execute(
            f"INSERT INTO draft_versions ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (version.id, version.project_id, version.idea_id, version.channel_id,
             version.origin, version.html, json.dumps(version.delta), version.template_id,
             version.llm_id, version.voice_id, version.instruction, version.created_at),
        )
        conn.commit()
    finally:
        conn.close()
    return version


def insert_if_current(version: DraftVersion, base_version_id: Optional[str]) -> Tuple[bool, Optional[DraftVersion]]:
    """Append `version` only if the idea's current version is still `base_version_id`
    (None meaning "there is none yet"). The check and the insert share one IMMEDIATE
    transaction, so two editor tabs can't both win. Returns (written, current)."""
    version.id = version.id or str(uuid.uuid4())
    version.created_at = version.created_at or _now()
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM draft_versions WHERE project_id = ? AND idea_id = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (version.project_id, version.idea_id),
        ).fetchone()
        current_id = row["id"] if row else None
        if current_id != base_version_id:
            conn.rollback()
            return False, _row(row) if row else None
        conn.execute(
            f"INSERT INTO draft_versions ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (version.id, version.project_id, version.idea_id, version.channel_id,
             version.origin, version.html, json.dumps(version.delta), version.template_id,
             version.llm_id, version.voice_id, version.instruction, version.created_at),
        )
        conn.commit()
        return True, version
    finally:
        conn.close()


def current(project_id: str, idea_id: str) -> Optional[DraftVersion]:
    conn = _connect()
    try:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM draft_versions WHERE project_id = ? AND idea_id = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (project_id, idea_id),
        ).fetchone()
        return _row(row) if row else None
    finally:
        conn.close()


def current_for_project(project_id: str) -> Dict[str, DraftVersion]:
    """{idea_id: current version} for every idea in the project that has one."""
    conn = _connect()
    try:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM draft_versions WHERE project_id = ? "
            "ORDER BY created_at ASC, rowid ASC",
            (project_id,),
        ).fetchall()
    finally:
        conn.close()
    out: Dict[str, DraftVersion] = {}
    for row in rows:            # ascending, so the last one written per idea wins
        out[row["idea_id"]] = _row(row)
    return out


def history(project_id: str, idea_id: str, limit: int, before: Optional[Tuple[str, int]] = None
            ) -> Tuple[List[DraftVersion], Optional[Tuple[str, int]]]:
    """Newest first. `before` is the (created_at, rowid) of the last item already seen."""
    conn = _connect()
    try:
        params: list = [project_id, idea_id]
        where = ""
        if before is not None:
            where = " AND (created_at < ? OR (created_at = ? AND rowid < ?))"
            params += [before[0], before[0], before[1]]
        rows = conn.execute(
            f"SELECT {_COLUMNS}, rowid AS _rowid FROM draft_versions "
            f"WHERE project_id = ? AND idea_id = ?{where} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (*params, limit + 1),
        ).fetchall()
    finally:
        conn.close()
    more = len(rows) > limit
    rows = rows[:limit]
    next_key = (rows[-1]["created_at"], rows[-1]["_rowid"]) if more and rows else None
    return [_row(r) for r in rows], next_key


def activity() -> Dict[Tuple[str, str], str]:
    """{(project_id, idea_id): time of the newest version}, across every project."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT project_id, idea_id, MAX(created_at) AS last FROM draft_versions "
            "GROUP BY project_id, idea_id"
        ).fetchall()
    finally:
        conn.close()
    return {(r["project_id"], r["idea_id"]): r["last"] for r in rows}


def delete_for_idea(cursor, project_id: str, idea_id: str) -> None:
    """For D2's idea delete, inside its transaction."""
    cursor.execute("DELETE FROM draft_versions WHERE project_id = ? AND idea_id = ?",
                   (project_id, idea_id))


def delete_for_project(cursor, project_id: str) -> None:
    """For D2's project delete, inside its transaction: a deleted project keeps no drafts."""
    cursor.execute("DELETE FROM draft_versions WHERE project_id = ?", (project_id,))
