"""Plugin service API (CORE-07): plugins calling core back with their own token."""

import json
import sqlite3
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import holds
import main
from conftest import API_TOKEN, example_plugin
from db_crypto import decrypt_value
from plugins import redemption
from plugins.contract import PLUGIN_CONTRACT_VERSION
from plugins.service_api import PREFIX, plugin_rate_limit_key

OTHER_TOKEN = "u" * 40


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def env(registered_user, plugins_config):
    plugins_config([
        example_plugin(name="waitlist", owns_holds=["example_hold"], api_token_file="example.token",
                       subscriptions=[{"event": "user.hold.lifted", "mode": "async"}]),
        example_plugin(name="other", owns_holds=["other_hold"], api_token_file="other.token",
                       subscriptions=[{"event": "user.registered", "mode": "async"}]),
    ], secrets={"other.token": OTHER_TOKEN})
    return SimpleNamespace(register=registered_user)


def call(method, path, token=API_TOKEN, **kwargs):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return TestClient(main.app).request(method, PREFIX + path, headers=headers, **kwargs)


# ---- authentication ---------------------------------------------------------

@pytest.mark.parametrize("token", [None, "wrong-token", "x" * 40])
def test_missing_or_wrong_token_is_401(env, token):
    response = call("GET", "/users/anyone", token=token)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.headers["X-Aftercare-Contract-Version"] == PLUGIN_CONTRACT_VERSION


def test_every_route_is_401_when_plugins_are_disabled(shared_db_path):
    for method, path in [("GET", "/holds/example_hold/users"), ("GET", "/users/u"),
                         ("PUT", "/users/u/holds/example_hold"), ("DELETE", "/users/u/holds/example_hold"),
                         ("POST", "/users/u/holds/example_hold/redeem-links")]:
        kwargs = {"json": {}} if method in ("PUT", "POST") else {}
        assert call(method, path, **kwargs).status_code == 401, (method, path)


def test_a_user_jwt_is_not_a_plugin_token(env, jwt_keys):
    from jwt_utils import create_jwt_token

    user_token = create_jwt_token(env.register())
    assert call("GET", "/holds/example_hold/users", token=user_token).status_code == 401


# ---- listing ----------------------------------------------------------------

def test_list_held_users_pages_oldest_first(env):
    ids = [env.register(username=f"user{i}") for i in range(3)]
    for user_id in ids:
        holds.place_hold(user_id, "example_hold", "waitlist", "Wait.")

    first = call("GET", "/holds/example_hold/users", params={"limit": 2})
    assert first.status_code == 200
    assert first.headers["X-Aftercare-Contract-Version"] == PLUGIN_CONTRACT_VERSION
    body = first.json()
    assert [u["user_id"] for u in body["users"]] == ids[:2]
    assert set(body["users"][0]) == {"user_id", "username", "email", "created_at", "held_since"}

    second = call("GET", "/holds/example_hold/users", params={"limit": 2, "cursor": body["next_cursor"]}).json()
    assert [u["user_id"] for u in second["users"]] == ids[2:]
    assert second["next_cursor"] is None


def test_listing_a_hold_it_does_not_own_is_403_and_logged(env, capsys):
    response = call("GET", "/holds/other_hold/users")
    assert response.status_code == 403 and response.json()["detail"] == "hold_not_owned"
    assert "does not own" in capsys.readouterr().out


def test_bad_cursor_is_400(env):
    assert call("GET", "/holds/example_hold/users", params={"cursor": "garbage"}).status_code == 400


# ---- one user ---------------------------------------------------------------

def test_get_user_returns_shared_fields_and_holds_only(env):
    user_id = env.register()
    holds.place_hold(user_id, "other_hold", "other", "Elsewhere.")
    body = call("GET", f"/users/{user_id}").json()
    assert set(body) == {"user_id", "username", "email", "created_at", "holds"}
    assert [(h["name"], h["owner"]) for h in body["holds"]] == [("other_hold", "other")]
    assert call("GET", "/users/no-such-user").status_code == 404


# ---- place and lift ---------------------------------------------------------

def test_place_then_lift(env, shared_db_path):
    user_id = env.register()

    placed = call("PUT", f"/users/{user_id}/holds/example_hold", json={"message": "On the list."})
    assert placed.status_code == 200 and placed.json()["changed"] is True
    assert call("PUT", f"/users/{user_id}/holds/example_hold", json={}).json()["changed"] is False
    assert [h["owner"] for h in holds.get_holds(user_id)] == ["waitlist"]

    lifted = call("DELETE", f"/users/{user_id}/holds/example_hold")
    assert lifted.status_code == 200 and lifted.json()["changed"] is True
    assert holds.get_holds(user_id) == []
    assert call("DELETE", f"/users/{user_id}/holds/example_hold").json()["changed"] is False

    with sqlite3.connect(shared_db_path) as conn:
        [(stored,)] = conn.execute(
            "SELECT envelope FROM plugin_outbox WHERE event = 'user.hold.lifted'").fetchall()
    data = json.loads(decrypt_value(stored))["data"]
    assert data["lifted_by"] == "plugin" and data["hold"] == "example_hold"


def test_place_and_lift_unowned_holds_are_403(env):
    user_id = env.register()
    holds.place_hold(user_id, "other_hold", "other", "")
    assert call("PUT", f"/users/{user_id}/holds/other_hold", json={}).status_code == 403
    assert call("DELETE", f"/users/{user_id}/holds/other_hold").status_code == 403
    assert holds.get_holds(user_id)[0]["name"] == "other_hold"


def test_unknown_user_is_404(env):
    assert call("PUT", "/users/nobody/holds/example_hold", json={}).status_code == 404
    assert call("DELETE", "/users/nobody/holds/example_hold").status_code == 404


def test_each_plugin_sees_only_its_own_permissions(env):
    user_id = env.register()
    assert call("PUT", f"/users/{user_id}/holds/other_hold", json={}, token=OTHER_TOKEN).status_code == 200
    assert call("PUT", f"/users/{user_id}/holds/example_hold", json={}, token=OTHER_TOKEN).status_code == 403


# ---- redeem links -----------------------------------------------------------

def test_new_redeem_link_replaces_the_old_one(env):
    user_id = env.register()
    holds.place_hold(user_id, "example_hold", "waitlist", "")

    first = call("POST", f"/users/{user_id}/holds/example_hold/redeem-links", json={})
    second = call("POST", f"/users/{user_id}/holds/example_hold/redeem-links", json={"ttl_hours": 2})
    assert first.status_code == second.status_code == 200
    assert second.json()["ttl_hours"] == 2

    def token(response):
        return parse_qs(urlsplit(response.json()["url"]).query)["redeem"][0]

    assert redemption.redeem(token(first)).ok is False
    assert redemption.redeem(token(second)).ok is True


def test_redeem_link_needs_the_hold_to_be_present(env):
    user_id = env.register()
    assert call("POST", f"/users/{user_id}/holds/example_hold/redeem-links", json={}).status_code == 404


def test_redeem_link_ttl_is_bounded(env):
    user_id = env.register()
    holds.place_hold(user_id, "example_hold", "waitlist", "")
    response = call("POST", f"/users/{user_id}/holds/example_hold/redeem-links", json={"ttl_hours": 500})
    assert response.status_code == 422


# ---- rate limiting ----------------------------------------------------------

def test_rate_limit_key_is_the_plugin_name_never_the_token(env):
    def key(header):
        return plugin_rate_limit_key(SimpleNamespace(headers={"authorization": header}))

    assert key(f"Bearer {API_TOKEN}") == "plugin:waitlist"
    assert key(f"Bearer {OTHER_TOKEN}") == "plugin:other"
    assert key("Bearer nope") == "plugin:unknown"
    assert API_TOKEN not in key(f"Bearer {API_TOKEN}")
