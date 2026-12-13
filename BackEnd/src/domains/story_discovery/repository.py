"""D1 persistence: business_profile and stories (migration 4,
aftercare_platform/db/migrations.py). The only module that writes SQL for them.

A profile save runs in one BEGIN IMMEDIATE transaction that checks the version, writes
the answers and bumps the version, so two clients can't interleave a check and a write.
Reading a profile that was never saved returns empty answers at version 0 and writes
nothing (a new account's reads change nothing, test_platform_schema).
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, List, Optional, Tuple

from db_manager import get_db_connection
from domains.story_discovery.model import Story, problem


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


def _decode(text) -> dict:
    try:
        value = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _read_profile(cur) -> Tuple[dict, int, Optional[str]]:
    row = cur.execute("SELECT answers_json, version, updated_at FROM business_profile WHERE id = 1").fetchone()
    if row is None:
        return {}, 0, None
    return _decode(row["answers_json"]), int(row["version"]), row["updated_at"]


def get_profile() -> Tuple[dict, int, Optional[str]]:
    """(answers, version, updated_at)."""
    conn = _connect()
    try:
        return _read_profile(conn.cursor())
    finally:
        conn.close()


def save_profile(changes: dict, expected_version: Optional[int]) -> Tuple[dict, int, str]:
    """Merge `changes` into the stored answers (a None value removes that answer) and
    bump the version. 412 version_mismatch when expected_version isn't current."""
    with _transaction() as cur:
        answers, version, _ = _read_profile(cur)
        if expected_version is not None and expected_version != version:
            raise problem(412, "version_mismatch",
                          "Your business survey was saved somewhere else since you loaded it. "
                          "Reload it and make your changes again.", current_version=version,
                          version=version, answers=answers)
        for qid, value in changes.items():
            if value is None:
                answers.pop(qid, None)
            else:
                answers[qid] = value
        stamp = now()
        cur.execute(
            "INSERT INTO business_profile (id, answers_json, version, updated_at) VALUES (1, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET answers_json = excluded.answers_json, "
            "version = excluded.version, updated_at = excluded.updated_at",
            (json.dumps(answers), version + 1, stamp))
        return answers, version + 1, stamp


def _story(row) -> Story:
    try:
        topics = json.loads(row["topics_json"] or "[]")
    except (TypeError, ValueError):
        topics = []
    return Story(id=row["id"], set_id=row["set_id"], position=row["position"], title=row["title"],
                 angle=row["angle"], why_relevant=row["why_relevant"],
                 topics=topics if isinstance(topics, list) else [], emotion=row["emotion"],
                 source=row["source"], created_at=row["created_at"])


def list_stories() -> List[Story]:
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM stories ORDER BY position").fetchall()
        return [_story(r) for r in rows]
    finally:
        conn.close()


def get_story(story_id: str) -> Optional[Story]:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
        return _story(row) if row else None
    finally:
        conn.close()


def replace_stories(stories: List[Story]) -> None:
    """The new set replaces the old in one transaction (BR-STORY-04)."""
    with _transaction() as cur:
        cur.execute("DELETE FROM stories")
        cur.executemany(
            "INSERT INTO stories (id, set_id, position, title, angle, why_relevant, topics_json, "
            "emotion, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(s.id, s.set_id, s.position, s.title, s.angle, s.why_relevant, json.dumps(s.topics),
              s.emotion, s.source, s.created_at) for s in stories])
