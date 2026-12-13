"""CORE-34: assistant access tokens - created by name, scoped, revocable, hash-stored."""

import sqlite3
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import assistant_tokens
import main
import shared_db


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def mcp_on(monkeypatch):
    monkeypatch.setenv("AFTERCARE_MCP_ENABLED", "true")


@pytest.fixture
def client(registered_user, jwt_keys, mcp_on):
    from jwt_utils import create_jwt_token
    user_id = registered_user()
    http = TestClient(main.app)
    http.user_id = user_id
    http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
    return http


def test_create_resolve_revoke(registered_user, mcp_on):
    user_id = registered_user()
    created = assistant_tokens.create(user_id, "Claude on my laptop", ["read", "generate"], 30)
    assert created["token"].startswith("aca_")

    principal = assistant_tokens.resolve(created["token"])
    assert principal.user_id == user_id
    assert principal.scopes == frozenset({"read", "generate"})
    assert principal.allows("read") and not principal.allows("write")

    assistant_tokens.revoke(user_id, created["id"])
    assert assistant_tokens.resolve(created["token"]) is None


def test_only_the_hash_is_stored(registered_user, shared_db_path, mcp_on):
    created = assistant_tokens.create(registered_user(), "t", ["read"], 30)
    with open(shared_db_path, "rb") as f:
        assert created["token"].encode() not in f.read()
    listed = assistant_tokens.list_for(assistant_tokens.resolve(created["token"]).user_id)
    assert "token" not in listed[0] and "token_hash" not in listed[0]


def test_expired_token_fails_and_is_listed_as_expired(registered_user, monkeypatch, mcp_on):
    user_id = registered_user()
    created = assistant_tokens.create(user_id, "t", ["read"], 30)
    future = time.time() + 31 * 24 * 3600
    monkeypatch.setattr(assistant_tokens.time, "time", lambda: future)
    assert assistant_tokens.resolve(created["token"]) is None
    assert assistant_tokens.list_for(user_id)[0]["status"] == "expired"


def test_garbage_and_unknown_tokens_look_the_same(registered_user, mcp_on):
    registered_user()
    for bad in (None, "", "not-a-token", "aca_" + "x" * 43, "aca_" + "x" * 500):
        assert assistant_tokens.resolve(bad) is None


def test_inactive_user_is_refused(registered_user, mcp_on):
    user_id = registered_user()
    created = assistant_tokens.create(user_id, "t", ["read"], 30)
    with shared_db.connection() as conn:
        conn.execute("UPDATE users SET is_active = 0 WHERE id = ?", (user_id,))
    assert assistant_tokens.resolve(created["token"]) is None


def test_cap_on_live_tokens(registered_user, monkeypatch, mcp_on):
    monkeypatch.setenv("AFTERCARE_MCP_MAX_TOKENS_PER_USER", "2")
    user_id = registered_user()
    first = assistant_tokens.create(user_id, "a", ["read"], 30)
    assistant_tokens.create(user_id, "b", ["read"], 30)
    with pytest.raises(HTTPException) as err:
        assistant_tokens.create(user_id, "c", ["read"], 30)
    assert err.value.status_code == 409 and "Revoke one" in err.value.detail
    # A revoked token frees its slot.
    assistant_tokens.revoke(user_id, first["id"])
    assistant_tokens.create(user_id, "c", ["read"], 30)


@pytest.mark.parametrize("name,scopes,days", [
    ("", ["read"], 30),
    ("x" * 81, ["read"], 30),
    ("ok", [], 30),
    ("ok", ["admin"], 30),
    ("ok", ["read"], 7),
])
def test_bad_input_is_refused(registered_user, mcp_on, name, scopes, days):
    with pytest.raises(HTTPException) as err:
        assistant_tokens.create(registered_user(), name, scopes, days)
    assert err.value.status_code == 400


def test_cannot_revoke_someone_elses_token(registered_user, mcp_on):
    alice = registered_user("alice")
    bob = registered_user("bob")
    created = assistant_tokens.create(alice, "t", ["read"], 30)
    with pytest.raises(HTTPException) as err:
        assistant_tokens.revoke(bob, created["id"])
    assert err.value.status_code == 404
    assert assistant_tokens.resolve(created["token"]) is not None


def test_last_used_is_written_at_most_once_a_minute(registered_user, shared_db_path, monkeypatch, mcp_on):
    created = assistant_tokens.create(registered_user(), "t", ["read"], 30)
    now = time.time()
    monkeypatch.setattr(assistant_tokens.time, "time", lambda: now)
    assistant_tokens.resolve(created["token"])
    monkeypatch.setattr(assistant_tokens.time, "time", lambda: now + 10)
    assistant_tokens.resolve(created["token"])
    with sqlite3.connect(shared_db_path) as conn:
        assert conn.execute("SELECT last_used_at FROM assistant_tokens").fetchone()[0] == now


# ---- routes ----------------------------------------------------------------

def test_routes_round_trip(client):
    created = client.post("/api/v2/assistant-tokens",
                          json={"name": "Claude", "scopes": ["read", "write"], "expires_days": 90})
    assert created.status_code == 200
    token = created.json()["token"]

    listed = client.get("/api/v2/assistant-tokens").json()
    assert [t["name"] for t in listed] == ["Claude"]
    assert token not in str(listed)

    assert client.delete(f"/api/v2/assistant-tokens/{listed[0]['id']}").status_code == 200
    assert client.get("/api/v2/assistant-tokens").json()[0]["status"] == "revoked"
    assert assistant_tokens.resolve(token) is None


def test_routes_404_while_mcp_is_off(client, monkeypatch):
    monkeypatch.delenv("AFTERCARE_MCP_ENABLED")
    assert client.get("/api/v2/assistant-tokens").status_code == 404
    assert client.post("/api/v2/assistant-tokens",
                       json={"name": "x", "scopes": ["read"], "expires_days": 90}).status_code == 404


def test_an_assistant_token_cannot_manage_tokens(client):
    """Only a browser session can mint tokens: an assistant can't give itself more."""
    token = client.post("/api/v2/assistant-tokens",
                        json={"name": "x", "scopes": ["read", "write", "generate"],
                              "expires_days": 90}).json()["token"]
    response = TestClient(main.app).get("/api/v2/assistant-tokens",
                                        headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
