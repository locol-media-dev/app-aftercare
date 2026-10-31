"""shared_db: one path, one way to connect, and the callers that now go through it."""

import sqlite3

import pytest

import db_manager
import shared_db
import user_management
from user_models import LoginUserRequest, RegisterUserRequest


def _tables(path):
    with sqlite3.connect(path) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_init_creates_users_table_in_the_overridden_path(shared_db_path):
    assert shared_db_path.exists()
    assert "users" in _tables(shared_db_path)


def test_init_is_idempotent(shared_db_path):
    shared_db.init_shared_schema()
    shared_db.init_shared_schema()
    assert "users" in _tables(shared_db_path)


def test_connection_commits_on_success(shared_db_path):
    with shared_db.connection() as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
    with sqlite3.connect(shared_db_path) as conn:
        assert conn.execute("SELECT x FROM t").fetchall() == [(1,)]


def test_connection_rolls_back_on_error_and_closes(shared_db_path):
    with shared_db.connection() as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")

    with pytest.raises(RuntimeError):
        with shared_db.connection() as conn:
            conn.execute("INSERT INTO t VALUES (1)")
            raise RuntimeError("boom")

    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")  # closed
    with sqlite3.connect(shared_db_path) as check:
        assert check.execute("SELECT COUNT(*) FROM t").fetchone() == (0,)


def test_db_manager_non_user_connection_is_the_shared_db(shared_db_path):
    conn = db_manager.get_db_connection(user_specific=False)
    try:
        path = conn.execute("PRAGMA database_list").fetchone()[2]
    finally:
        conn.close()
    assert path == str(shared_db_path.resolve())


def test_register_then_login_uses_the_shared_db(shared_db_path, db_encryption_key, bifrost_off):
    registered = user_management.register_user(RegisterUserRequest(
        username="alice", email="alice@example.com", password="pw-long-enough",
    ))
    assert registered.success, registered
    assert (shared_db_path.parent / "users" / f"{registered.user_id}.sqlite").exists()

    taken = user_management.register_user(RegisterUserRequest(
        username="alice", email="other@example.com", password="pw-long-enough",
    ))
    assert taken.success is False

    login = user_management.login_user(LoginUserRequest(username="alice", password="pw-long-enough"))
    assert login.authenticated is True
    assert login.user_id == registered.user_id
