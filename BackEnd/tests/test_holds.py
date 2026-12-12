"""Account holds (CORE-06): storage primitives, login outcomes, per-request enforcement."""

import pytest
from fastapi.testclient import TestClient

import holds
import main
import user_management
from user_models import LoginUserRequest


# ---- primitives -------------------------------------------------------------

def test_place_get_and_lift(registered_user):
    user_id = registered_user()
    assert holds.get_holds(user_id) == []
    assert holds.has_holds(user_id) is False

    holds.place_hold(user_id, "example_hold", "example-plugin", "Do the thing.")
    [hold] = holds.get_holds(user_id)
    assert (hold["name"], hold["owner"], hold["message"]) == ("example_hold", "example-plugin", "Do the thing.")
    assert holds.has_holds(user_id) is True

    assert holds.lift_hold(user_id, "example_hold") is True
    assert holds.lift_hold(user_id, "example_hold") is False
    assert holds.has_holds(user_id) is False


def test_a_user_can_hold_several(registered_user):
    user_id = registered_user()
    holds.place_hold(user_id, "first", "a", "One.")
    holds.place_hold(user_id, "second", "b", "Two.")
    assert [h["name"] for h in holds.get_holds(user_id)] == ["first", "second"]


def test_replacing_keeps_owner_and_queue_position(registered_user):
    user_id = registered_user()
    holds.place_hold(user_id, "example_hold", "example-plugin", "Old.")
    [before] = holds.get_holds(user_id)
    holds.place_hold(user_id, "example_hold", "someone-else", "New.")
    [after] = holds.get_holds(user_id)
    assert after["message"] == "New."
    assert after["owner"] == "example-plugin"
    assert after["created_at"] == before["created_at"]


def test_messages_are_cleaned_on_the_way_in(registered_user):
    user_id = registered_user()
    holds.place_hold(user_id, "example_hold", "p", "  line one\nline\ttwo\x00 " + "x" * 400)
    [hold] = holds.get_holds(user_id)
    assert "\n" not in hold["message"] and "\x00" not in hold["message"]
    assert hold["message"].startswith("line one line two")
    assert len(hold["message"]) <= 300


def test_users_with_hold_pages_oldest_first(registered_user):
    ids = [registered_user(username=f"user{i}") for i in range(5)]
    for user_id in ids:
        holds.place_hold(user_id, "queue", "p", "Wait.")
    holds.place_hold(ids[0], "other", "p", "")

    seen, cursor = [], None
    while True:
        page, cursor = holds.users_with_hold("queue", limit=2, cursor=cursor)
        seen += [u["user_id"] for u in page]
        if cursor is None:
            break
    assert seen == ids
    assert set(page[0]) == {"user_id", "username", "email", "created_at", "held_since"}


def test_users_with_hold_rejects_a_forged_cursor(shared_db_path):
    with pytest.raises(ValueError):
        holds.users_with_hold("queue", cursor="not-a-cursor")


# ---- login ------------------------------------------------------------------

def _login(username, password):
    return user_management.login_user(LoginUserRequest(username=username, password=password))


def test_correct_password_on_held_account_returns_holds_and_no_auth(registered_user):
    user_id = registered_user(username="alice", password="right-password")
    holds.place_hold(user_id, "example_hold", "p", "Check your inbox.")

    response = _login("alice", "right-password")
    assert response.authenticated is False
    assert response.user_id is None
    assert [(h.name, h.message) for h in response.holds] == [("example_hold", "Check your inbox.")]


def test_wrong_password_on_held_account_reveals_nothing(registered_user):
    user_id = registered_user(username="alice", password="right-password")
    holds.place_hold(user_id, "example_hold", "p", "Check your inbox.")

    wrong = _login("alice", "wrong").model_dump_json()
    unknown = _login("nobody", "wrong").model_dump_json()
    # Identical to an unknown user's response: no way to tell the account exists,
    # let alone that it is held.
    assert wrong == unknown
    assert "Check your inbox" not in wrong


def test_lifting_the_last_hold_restores_login(registered_user):
    user_id = registered_user(username="alice", password="right-password")
    holds.place_hold(user_id, "a", "p", "")
    holds.place_hold(user_id, "b", "p", "")

    holds.lift_hold(user_id, "a")
    assert _login("alice", "right-password").authenticated is False
    holds.lift_hold(user_id, "b")
    assert _login("alice", "right-password").authenticated is True


# ---- per-request enforcement ------------------------------------------------

def _get_projects(user_id):
    from jwt_utils import create_jwt_token

    token = create_jwt_token(user_id)
    return TestClient(main.app).get(
        "/api/get-projects/", headers={"Authorization": f"Bearer {token}"}
    )


def test_held_token_is_refused_when_plugins_enabled(registered_user, jwt_keys, monkeypatch):
    user_id = registered_user()
    holds.place_hold(user_id, "example_hold", "p", "")
    # Enabled after registering: with no plugins.yaml in place, registration itself
    # would be refused (fail closed). Only the per-request check is under test here.
    monkeypatch.setenv("AFTERCARE_PLUGINS_ENABLED", "true")

    response = _get_projects(user_id)
    assert response.status_code == 403
    # problem+json since step 2: detail unchanged (Web reads it), plus a stable code.
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["detail"] == "account_on_hold"
    assert response.json()["code"] == "account_on_hold"

    holds.lift_hold(user_id, "example_hold")
    assert _get_projects(user_id).status_code == 200


def test_hold_check_is_skipped_when_plugins_disabled(registered_user, jwt_keys, monkeypatch):
    monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED", raising=False)
    user_id = registered_user()
    holds.place_hold(user_id, "example_hold", "p", "")

    calls = []
    monkeypatch.setattr(holds, "has_holds", lambda *a, **k: calls.append(a) or True)
    assert _get_projects(user_id).status_code == 200
    assert calls == []
