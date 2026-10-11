"""Registration outcomes that hold in every edition (CORE-09 built-in checks, CORE-10)."""

import sqlite3

import pytest

import user_management
from user_models import RegisterUserRequest


def _register(username="alice", email="alice@example.com", password="pw-long-enough", **extra):
    return user_management.register_user(RegisterUserRequest(
        username=username, email=email, password=password, **extra,
    ))


def _user_count(path):
    with sqlite3.connect(path) as conn:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


@pytest.fixture
def env(shared_db_path, db_encryption_key, bifrost_off):
    return shared_db_path


def test_success_shape(env):
    response = _register()
    assert response.success is True
    assert response.reasons == [] and response.holds == []
    assert response.error is None


@pytest.mark.parametrize("email", [
    "", "   ", "no-at-sign", "two@@example.com", "a@b@c", "@example.com", "alice@",
    "al ice@example.com", "a" * 250 + "@example.com",
])
def test_invalid_email_is_rejected_with_a_reason_and_writes_nothing(env, email):
    response = _register(email=email)
    assert response.success is False
    assert response.message == "Registration was not completed"
    assert len(response.reasons) == 1 and "email" in response.reasons[0].lower()
    assert _user_count(env) == 0


def test_email_is_trimmed(env):
    _register(email="  alice@example.com  ")
    with sqlite3.connect(env) as conn:
        assert conn.execute("SELECT email FROM users").fetchone()[0] == "alice@example.com"


def test_every_built_in_problem_is_reported_at_once(env):
    response = _register(username=" ", email="nope", password="")
    assert response.success is False
    assert len(response.reasons) == 3


def test_username_taken_is_a_reason(env):
    _register()
    response = _register(email="other@example.com")
    assert response.success is False
    assert response.reasons == ["Username is already taken. Please choose a different username."]
    assert _user_count(env) == 1


def test_created_at_is_stamped_by_the_server(env):
    _register(created_at="1999-01-01T00:00:00")
    with sqlite3.connect(env) as conn:
        created_at = conn.execute("SELECT created_at FROM users").fetchone()[0]
    assert not created_at.startswith("1999")
    assert created_at.endswith("+00:00")


def test_server_error_returns_a_reference_not_the_exception(env, monkeypatch, capsys):
    import db_manager

    def explode(user_id):
        raise RuntimeError("secret path /app/BackEnd/db/users/xyz.sqlite")

    monkeypatch.setattr(db_manager, "init_user_database", explode)
    response = _register()

    assert response.success is False
    assert response.message == "Registration failed"
    assert "secret" not in response.model_dump_json()
    assert response.error and len(response.error) == 8
    # The detail is in the server log, findable by the reference.
    assert f"ref {response.error}" in capsys.readouterr().out
