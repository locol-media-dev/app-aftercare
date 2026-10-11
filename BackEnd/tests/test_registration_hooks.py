"""Registration running through the decision hook (CORE-09, sync half)."""

import json
import sqlite3

import pytest

import bifrost_manager
import holds
import user_management
from conftest import example_plugin
from plugins import delivery
from plugins.delivery import DeliveryResult
from user_models import LoginUserRequest, RegisterUserRequest


@pytest.fixture
def env(shared_db_path, db_encryption_key, bifrost_off, plugins_config, monkeypatch):
    """Plugins on, one password plugin and one hold-placing plugin, scripted answers."""
    plugins_config([
        example_plugin(name="password-check", sensitive_fields=["password"]),
        example_plugin(name="gatekeeper", owns_holds=["example_hold"]),
    ])
    answers, calls = {}, []

    def fake_deliver(plugin, event, delivery_id, body, timeout_seconds):
        calls.append((plugin.name, json.loads(body)))
        answer = answers.get(plugin.name, {"decision": "allow"})
        return DeliveryResult(True, 200, json.dumps(answer).encode(), None, 0)

    monkeypatch.setattr(delivery, "deliver", fake_deliver)

    provisioned = []
    monkeypatch.setattr(bifrost_manager, "provision_default_llm",
                        lambda user_id, username=None: provisioned.append(user_id))

    return {"db": shared_db_path, "answers": answers, "calls": calls, "provisioned": provisioned}


def _register(username="alice", password="pw-123456", email="alice@example.com"):
    return user_management.register_user(RegisterUserRequest(
        username=username, email=email, password=password))


def _users(db):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT username FROM users").fetchall()


def test_reject_writes_nothing_and_returns_reasons(env):
    env["answers"]["password-check"] = {"decision": "reject", "messages": ["Too short"]}
    response = _register()
    assert response.success is False
    assert response.message == "Registration was not completed"
    assert response.reasons == ["Too short"]
    assert _users(env["db"]) == []
    assert env["provisioned"] == []


def test_plugin_failure_with_deny_reads_as_temporarily_unavailable(env, monkeypatch):
    monkeypatch.setattr(delivery, "deliver",
                        lambda *a, **k: DeliveryResult(False, None, b"", "timeout", 0))
    response = _register()
    assert response.success is False
    assert response.reasons == [user_management.REGISTRATION_UNAVAILABLE]
    assert _users(env["db"]) == []


def test_holds_are_stored_returned_and_skip_bifrost(env):
    env["answers"]["gatekeeper"] = {"decision": "allow", "holds": [
        {"name": "example_hold", "message": "You're on the list."}]}
    response = _register()
    assert response.success is True
    assert [(h.name, h.message) for h in response.holds] == [("example_hold", "You're on the list.")]
    assert [h["owner"] for h in holds.get_holds(response.user_id)] == ["gatekeeper"]
    assert env["provisioned"] == []

    login = user_management.login_user(LoginUserRequest(username="alice", password="pw-123456"))
    assert login.authenticated is False and login.holds


def test_unheld_registration_provisions_bifrost(env):
    response = _register()
    assert response.success is True and response.holds == []
    assert env["provisioned"] == [response.user_id]


def test_username_taken_is_decided_before_any_plugin_is_called(env):
    _register()
    env["calls"].clear()
    response = _register(email="other@example.com")
    assert response.reasons == [user_management.USERNAME_TAKEN]
    assert env["calls"] == []


def test_built_in_problems_are_decided_before_any_plugin_is_called(env):
    response = _register(email="not-an-email")
    assert response.success is False
    assert env["calls"] == []


def test_password_goes_only_to_the_opted_in_plugin(env):
    _register(password="s3cret-pw")
    sent = dict(env["calls"])
    assert sent["password-check"]["data"]["password"] == "s3cret-pw"
    assert "password" not in sent["gatekeeper"]["data"]
    assert sent["gatekeeper"]["data"] == {"username": "alice", "email": "alice@example.com"}


def test_holds_insert_failure_leaves_no_user_behind(env, monkeypatch):
    env["answers"]["gatekeeper"] = {"decision": "allow", "holds": [{"name": "example_hold"}]}

    def broken_place_hold(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(user_management, "place_hold", broken_place_hold)
    response = _register()
    assert response.success is False and response.error
    assert _users(env["db"]) == []


def test_flag_off_skips_plugins_entirely(shared_db_path, db_encryption_key, bifrost_off, monkeypatch):
    called = []
    monkeypatch.setattr(delivery, "deliver", lambda *a, **k: called.append(a))
    response = _register()
    assert response.success is True
    assert response.holds == [] and response.reasons == []
    assert called == []
