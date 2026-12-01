"""Plugin-requested account expiry (CORE-15): DELETE /api/plugin/v1/users/{id}."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

import accounts
import bifrost_manager
import holds
import main
import user_management
from conftest import API_TOKEN, example_plugin
from db_crypto import decrypt_value
from plugins.service_api import PREFIX
from user_models import LoginUserRequest, RegisterUserRequest

PASSWORD = "correct-horse-battery"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


def plugin_entry(**overrides):
    settings = {
        "name": "verifier", "owns_holds": ["example_hold"], "api_token_file": "example.token",
        "may_delete_held_accounts": True,
        "subscriptions": [{"event": "user.deleted", "mode": "async"}],
    }
    settings.update(overrides)
    return example_plugin(**settings)


@pytest.fixture
def env(shared_db_path, db_encryption_key, bifrost_off, plugins_config, monkeypatch):
    # Accounts are registered with plugins off (no hooks, no outbox), then held by hand.
    def register(username="alice", hold=True, login_first=False):
        monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED", raising=False)
        response = user_management.register_user(RegisterUserRequest(
            username=username, email=f"{username}@example.com", password=PASSWORD))
        assert response.success
        if login_first:
            assert user_management.login_user(LoginUserRequest(username=username, password=PASSWORD)).authenticated
        if hold:
            holds.place_hold(response.user_id, "example_hold", "verifier", "Verify.")
        monkeypatch.setenv("AFTERCARE_PLUGINS_ENABLED", "true")
        return response.user_id

    plugins_config([plugin_entry()])
    return {"db": shared_db_path, "register": register, "config": plugins_config}


def delete(user_id, token=API_TOKEN):
    return TestClient(main.app).delete(f"{PREFIX}/users/{user_id}",
                                       headers={"Authorization": f"Bearer {token}"})


def count(db, sql, *params):
    with sqlite3.connect(db) as conn:
        return conn.execute(sql, params).fetchone()[0]


def test_deletes_a_never_admitted_held_account(env):
    user_id = env["register"]()
    user_file = env["db"].parent / "users" / f"{user_id}.sqlite"
    assert user_file.exists()

    response = delete(user_id)
    assert response.status_code == 200
    assert response.json() == {"user_id": user_id, "deleted": True}
    assert count(env["db"], "SELECT COUNT(*) FROM users WHERE id = ?", user_id) == 0
    assert count(env["db"], "SELECT COUNT(*) FROM account_holds WHERE user_id = ?", user_id) == 0
    assert not user_file.exists()


def test_emits_user_deleted_without_pii(env):
    user_id = env["register"]()
    delete(user_id)
    with sqlite3.connect(env["db"]) as conn:
        [(stored,)] = conn.execute("SELECT envelope FROM plugin_outbox WHERE event = 'user.deleted'").fetchall()
    data = json.loads(decrypt_value(stored))["data"]
    assert data == {"user_id": user_id, "deleted_by": "verifier"}


def test_username_can_register_again(env):
    first = env["register"]()
    delete(first)
    second = env["register"](hold=False)
    assert second != first


def test_unknown_user_is_404(env):
    assert delete("no-such-user").status_code == 404


def test_not_permitted_without_the_flag(env):
    env["config"]([plugin_entry(may_delete_held_accounts=False)])
    user_id = env["register"]()
    response = delete(user_id)
    assert response.status_code == 409 and response.json()["detail"] == "not_permitted"


def test_no_owned_hold(env):
    user_id = env["register"](hold=False)
    response = delete(user_id)
    assert response.status_code == 409 and response.json()["detail"] == "no_owned_hold"


def test_someone_elses_hold_does_not_count(env):
    user_id = env["register"](hold=False)
    holds.place_hold(user_id, "other_hold", "someone-else", "")
    assert delete(user_id).json()["detail"] == "no_owned_hold"


def test_has_logged_in(env):
    user_id = env["register"](login_first=True)
    response = delete(user_id)
    assert response.status_code == 409 and response.json()["detail"] == "has_logged_in"
    assert count(env["db"], "SELECT COUNT(*) FROM users WHERE id = ?", user_id) == 1


def test_provisioned(env, monkeypatch):
    user_id = env["register"]()
    monkeypatch.setattr(bifrost_manager, "is_provisioned", lambda uid: True)
    response = delete(user_id)
    assert response.status_code == 409 and response.json()["detail"] == "provisioned"


def test_file_removal_failure_still_deletes_the_account(env, monkeypatch, capsys):
    user_id = env["register"]()

    def refuse(path):
        raise PermissionError("locked")

    monkeypatch.setattr(accounts.os, "remove", refuse)
    assert delete(user_id).status_code == 200
    assert count(env["db"], "SELECT COUNT(*) FROM users WHERE id = ?", user_id) == 0
    assert "could not remove" in capsys.readouterr().out


def test_is_provisioned_is_false_for_a_fresh_account(env):
    user_id = env["register"]()
    assert bifrost_manager.is_provisioned(user_id) is False
    assert bifrost_manager.is_provisioned("no-such-user") is False


@pytest.mark.parametrize("overrides, fragment", [
    ({"may_delete_held_accounts": "yes"}, "true or false"),
    ({"owns_holds": None}, "needs owns_holds"),
    ({"api_token_file": None}, "needs an api_token_file"),
])
def test_config_validation(plugins_config, overrides, fragment):
    entry = plugin_entry()
    for key, value in overrides.items():
        if value is None:
            entry.pop(key)
        else:
            entry[key] = value
    state = plugins_config([entry])
    assert any(fragment in e for e in state.errors), state.errors
