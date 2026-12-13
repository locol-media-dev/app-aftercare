"""G1 identity's SQL: the account row in the shared database, and reading the user's own
file for an export (04a §3).

The account lives in the shared database (`users`, `account_holds`, ...); everything the
user made lives in their own file. Nothing here decides anything: the service checks the
password and the rules, this module only reads and writes.
"""
import sqlite3
from typing import Callable, Optional

import shared_db

# A closed account keeps its row so its username stays taken: Bifrost knows a user by
# username, and a new account with the same name would inherit the old virtual key and
# its spend (accounts.py). The row keeps only id, username and dates.
CLOSED_PASSWORD_HASH = "!closed"


def account_row(user_id: str) -> Optional[dict]:
    """The active account, or None (unknown or closed)."""
    with shared_db.connection() as conn:
        row = conn.execute(
            "SELECT id, username, email, password_hash, created_at, last_login "
            "FROM users WHERE id = ? AND is_active = 1", (user_id,)).fetchone()
    if row is None:
        return None
    return dict(zip(("id", "username", "email", "password_hash", "created_at", "last_login"), row))


def is_active(user_id: str) -> bool:
    with shared_db.connection() as conn:
        return conn.execute("SELECT 1 FROM users WHERE id = ? AND is_active = 1",
                            (user_id,)).fetchone() is not None


def set_password_hash(user_id: str, password_hash: str) -> None:
    with shared_db.connection() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ? AND is_active = 1",
                     (password_hash, user_id))


def set_email(user_id: str, email: str) -> None:
    with shared_db.connection() as conn:
        conn.execute("UPDATE users SET email = ? WHERE id = ? AND is_active = 1", (email, user_id))


def close_account(user_id: str, in_transaction: Callable[[sqlite3.Connection, list], None]) -> None:
    """Remove what the shared database keeps for the user and tombstone the row, in one
    transaction. `in_transaction(conn, scanner_apps)` runs inside it, with the
    (app_id, plugin) pairs that had a scan schedule, so events commit with the change."""
    with shared_db.connection() as conn:
        scanner_apps = [tuple(r) for r in conn.execute(
            "SELECT DISTINCT app_id, plugin FROM app_scanner_schedules WHERE user_id = ?", (user_id,))]
        for statement in (
            "DELETE FROM account_holds WHERE user_id = ?",
            "DELETE FROM hold_redemptions WHERE user_id = ?",
            "DELETE FROM hold_sessions WHERE user_id = ?",
            "DELETE FROM assistant_tokens WHERE user_id = ?",
            "DELETE FROM oauth_codes WHERE user_id = ?",
            "DELETE FROM oauth_clients WHERE owner_user_id = ?",
            "DELETE FROM app_scanner_schedules WHERE user_id = ?",
            "DELETE FROM scan_run_index WHERE user_id = ?",
        ):
            conn.execute(statement, (user_id,))
        conn.execute("UPDATE users SET email = '', password_hash = ?, is_active = 0 WHERE id = ?",
                     (CLOSED_PASSWORD_HASH, user_id))
        in_transaction(conn, scanner_apps)


def user_setting(key: str) -> Optional[str]:
    """One value from the current user's user_settings (start_page is G1's key)."""
    from db_manager import get_db_connection
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT value FROM user_settings WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def set_user_setting(key: str, value: str) -> None:
    from db_manager import get_db_connection
    conn = get_db_connection()
    try:
        conn.execute("INSERT INTO user_settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        conn.commit()
    finally:
        conn.close()


# What an export reads: every table of the current schema (aftercare_platform/db/
# migrations.py), each with its own fixed query, so no table name is interpolated. A new
# per-user table should be added here too; test_account.py fails until it is.
EXPORT_QUERIES = {name: f"SELECT * FROM {name}" for name in (
    "user_settings", "business_profile", "stories", "projects", "project_data",
    "post_ideas", "idea_list_versions", "idea_stars", "idea_snippets", "draft_versions",
    "voices", "channels", "channel_tags", "prompts", "prompt_tags", "llms",
    "apps", "app_scanner_settings", "scan_runs", "scan_findings", "scan_run_steps",
    "scan_run_output", "scan_run_explanations",
)}


def current_tables() -> set:
    """The tables in the current user's file (for the test that keeps EXPORT_QUERIES whole)."""
    from db_manager import get_db_connection
    conn = get_db_connection()
    try:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
    finally:
        conn.close()


def user_tables() -> dict:
    """Every exported table in the current user's file, as lists of row dicts. The
    service decides what to mask."""
    from db_manager import get_db_connection
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    try:
        present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return {name: [dict(row) for row in conn.execute(query)]
                for name, query in EXPORT_QUERIES.items() if name in present}
    finally:
        conn.close()
