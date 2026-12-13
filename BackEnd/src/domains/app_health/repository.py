"""D4 app_health storage: the per-user connection and the two shared-DB tables.

Per-user rows (settings, runs, findings) are written by scans.py on a connection from
connect(): the current user's own file (CLAUDE.md §4.2). The apps table's SQL is here.

Two tables live in the shared DB because a plugin, which knows no user's file, has to
reach them (CORE-58):
- scan_run_index: run id -> (user, plugin). Says whose run a plugin is reporting on.
- app_scanner_schedules: every schedule that isn't Off, so a plugin can page them.
They hold ids and the schedule only: never answers, paths or addresses.
"""
import json
import sqlite3
import time
from contextlib import contextmanager
from typing import Iterable, List, Optional

import shared_db
from db_manager import get_db_connection


def connect() -> sqlite3.Connection:
    """The current user's database (the request's, or a pinned user's)."""
    return get_db_connection()


IntegrityError = sqlite3.IntegrityError

# ---- apps (per-user; apps.py decides, this module only reads and writes) ------------
_APP_COLUMNS = "id, name, survey_json, created_at, updated_at"


def app_rows(conn) -> list:
    return conn.execute(f"SELECT {_APP_COLUMNS} FROM apps ORDER BY name COLLATE NOCASE").fetchall()


def app_row(conn, app_id: str):
    return conn.execute(f"SELECT {_APP_COLUMNS} FROM apps WHERE id = ?", (app_id,)).fetchone()


def app_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0]


def insert_app(conn, app_id: str, name: str, survey_json: str, now: float) -> None:
    """Raises IntegrityError for a name the user already has."""
    conn.execute(f"INSERT INTO apps ({_APP_COLUMNS}) VALUES (?, ?, ?, ?, ?)",
                 (app_id, name, survey_json, now, now))


def update_app(conn, app_id: str, name: str, survey_json: str, now: float) -> None:
    """Raises IntegrityError for a name the user already has."""
    conn.execute("UPDATE apps SET name = ?, survey_json = ?, updated_at = ? WHERE id = ?",
                 (name, survey_json, now, app_id))


def delete_app(conn, app_id: str) -> None:
    conn.execute("DELETE FROM apps WHERE id = ?", (app_id,))


def _shared():
    return shared_db.connection()


def user_exists(user_id: str) -> bool:
    with _shared() as conn:
        return conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is not None


# ---- scan_run_index ----------------------------------------------------------------

def index_run(run_id: str, user_id: str, plugin_name: str) -> None:
    with _shared() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        sconn.execute("INSERT INTO scan_run_index (run_id, user_id, plugin, created_at) VALUES (?, ?, ?, ?)",
                      (run_id, user_id, plugin_name, time.time()))


def unindex(run_ids: Iterable[str]) -> None:
    run_ids = list(run_ids or [])
    if not run_ids:
        return
    with _shared() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        sconn.executemany("DELETE FROM scan_run_index WHERE run_id = ?", [(r,) for r in run_ids])


def run_owner(run_id: str, plugin_name: str) -> Optional[str]:
    """The user whose run this is, if the run was issued to this plugin; else None."""
    with _shared() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        row = sconn.execute("SELECT user_id, plugin FROM scan_run_index WHERE run_id = ?", (run_id,)).fetchone()
    if row is None or row[1] != plugin_name:
        return None
    return row[0]


def users_with_runs_before(cutoff: float) -> List[str]:
    with _shared() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        return [r[0] for r in sconn.execute(
            "SELECT DISTINCT user_id FROM scan_run_index WHERE created_at < ?", (cutoff,)).fetchall()]


# ---- app_scanner_schedules ---------------------------------------------------------

def put_schedule(sconn, user_id: str, app_id: str, plugin: str, scanner: str, schedule: dict) -> None:
    sconn.execute(
        "INSERT INTO app_scanner_schedules (user_id, app_id, plugin, scanner, schedule, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, app_id, plugin, scanner) "
        "DO UPDATE SET schedule = excluded.schedule, updated_at = excluded.updated_at",
        (user_id, app_id, plugin, scanner, json.dumps(schedule), time.time()))


def drop_schedule(sconn, user_id: str, app_id: str, plugin: str, scanner: str) -> None:
    sconn.execute("DELETE FROM app_scanner_schedules WHERE user_id = ? AND app_id = ? "
                  "AND plugin = ? AND scanner = ?", (user_id, app_id, plugin, scanner))


def has_schedule(user_id: str, app_id: str, plugin: str, scanner: str) -> bool:
    with _shared() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        return sconn.execute("SELECT 1 FROM app_scanner_schedules WHERE user_id = ? AND app_id = ? "
                             "AND plugin = ? AND scanner = ?",
                             (user_id, app_id, plugin, scanner)).fetchone() is not None


def forget_app_rows(sconn, user_id: str, app_id: str, run_ids: Iterable[str]) -> None:
    sconn.execute("DELETE FROM app_scanner_schedules WHERE user_id = ? AND app_id = ?", (user_id, app_id))
    sconn.executemany("DELETE FROM scan_run_index WHERE run_id = ?", [(r,) for r in run_ids])


def schedules_page(plugin_name: str, after: tuple, limit: int) -> list:
    """Up to limit + 1 schedule rows for one plugin after the (user, app, scanner) key."""
    with _shared() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        return sconn.execute(
            "SELECT user_id, app_id, scanner, schedule FROM app_scanner_schedules WHERE plugin = ? "
            "AND (user_id, app_id, scanner) > (?, ?, ?) ORDER BY user_id, app_id, scanner LIMIT ?",
            (plugin_name, *after, limit + 1)).fetchall()


@contextmanager
def shared_transaction():
    """One shared-DB transaction with the app-scanner tables in place: for writing the
    schedule rows and queuing their plugin events together."""
    with _shared() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        yield sconn
