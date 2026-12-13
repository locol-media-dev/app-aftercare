"""Step 8, G1: account self-service under /api/v2/account (API-GAP-28), and a refused
registration is a clean, non-2xx problem (F-17, ACC-FR-002, GEN-API-003).
"""
import json
import os

import pytest
from fastapi.testclient import TestClient

import db_manager
import main
import shared_db
from conftest import example_plugin

PASSWORD = "correct horse"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def client(registered_user, jwt_keys):
    from jwt_utils import create_jwt_token

    def make(username="alice"):
        user_id = registered_user(username=username, password=PASSWORD)
        http = TestClient(main.app)
        http.user_id = user_id
        http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
        return http
    return make


def _login(username, password):
    import user_management
    from user_models import LoginUserRequest
    return user_management.login_user(LoginUserRequest(username=username, password=password))


# ---- reading the account -------------------------------------------------------------

def test_get_account_never_shows_the_hash(client):
    body = client().get("/api/v2/account").json()
    assert body["username"] == "alice" and body["email"] == "alice@example.com"
    assert "password_hash" not in body and "$2" not in json.dumps(body)


# ---- password ------------------------------------------------------------------------------

def test_change_password(client):
    http = client()
    r = http.patch("/api/v2/account/password", json={"current_password": "wrong", "new_password": "new password 1"})
    assert r.status_code == 403 and r.json()["code"] == "password_incorrect"
    r = http.patch("/api/v2/account/password", json={"current_password": PASSWORD, "new_password": "x"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_password"
    r = http.patch("/api/v2/account/password", json={"current_password": PASSWORD, "new_password": "new password 1"})
    assert r.status_code == 204
    assert _login("alice", "new password 1").authenticated is True
    assert _login("alice", PASSWORD).authenticated is False


def test_account_changes_are_rate_limited(client):
    http = client()
    codes = [http.patch("/api/v2/account/password",
                        json={"current_password": "wrong", "new_password": "new password 1"}).status_code
             for _ in range(6)]
    assert codes[:5] == [403] * 5 and codes[5] == 429


# ---- email --------------------------------------------------------------------------------

def test_change_email(client):
    http = client()
    assert http.patch("/api/v2/account/email", json={"password": "wrong", "email": "a@b.c"}).status_code == 403
    r = http.patch("/api/v2/account/email", json={"password": PASSWORD, "email": "not an email"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_email"
    r = http.patch("/api/v2/account/email", json={"password": PASSWORD, "email": " new@example.com "})
    assert r.status_code == 200 and r.json()["email"] == "new@example.com"
    assert http.get("/api/v2/account").json()["email"] == "new@example.com"


# ---- export -------------------------------------------------------------------------------

def test_export_has_everything_and_masks_keys(client):
    http = client()
    http.post("/api/v2/llms", json={"id": "mine", "name": "Mine", "APIstyle": "openai",
                                    "APIkey": "sk-very-secret-key", "model": "m"})
    http.post("/api/v2/projects", json={"name": "Bakery", "question_set": "Tell your story"})
    assert http.post("/api/v2/account:export", json={"password": "wrong"}).status_code == 403
    r = http.post("/api/v2/account:export", json={"password": PASSWORD})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    body = r.json()
    assert body["account"]["username"] == "alice"
    assert [p["name"] for p in body["tables"]["projects"]] == ["Bakery"]
    assert "sk-very-secret-key" not in r.text and "password_hash" not in r.text
    assert "mine" in [l["id"] for l in body["tables"]["llms"]]


def test_export_covers_every_table(user_db):
    """A new per-user table must be added to EXPORT_QUERIES (or this fails)."""
    from domains.identity import repository
    assert repository.current_tables() <= set(repository.EXPORT_QUERIES)


# ---- closing the account ----------------------------------------------------------------

def test_close_account(client):
    import assistant_tokens
    http = client()
    assistant_tokens.create(http.user_id, "t", ["read"], 30)
    path = db_manager.get_user_db_path(http.user_id)
    assert os.path.exists(path)

    r = http.request("DELETE", "/api/v2/account", json={"password": "wrong"})
    assert r.status_code == 403 and os.path.exists(path)
    assert http.request("DELETE", "/api/v2/account", json={"password": PASSWORD}).status_code == 204

    assert not os.path.exists(path)
    gone = http.get("/api/v2/projects")
    assert gone.status_code == 401 and gone.json()["code"] == "account_gone"
    assert not os.path.exists(path)                     # the refused request made no file
    assert _login("alice", PASSWORD).authenticated is False
    with shared_db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM assistant_tokens WHERE user_id = ?",
                            (http.user_id,)).fetchone()[0] == 0
        row = conn.execute("SELECT email, is_active FROM users WHERE id = ?", (http.user_id,)).fetchone()
    assert tuple(row) == ("", 0)


def test_a_closed_username_stays_taken(client, jwt_keys):
    """Bifrost knows a user by username; no new account may inherit the old key."""
    http = client()
    http.request("DELETE", "/api/v2/account", json={"password": PASSWORD})
    r = TestClient(main.app).post("/api/register-user", json={
        "username": "alice", "email": "alice2@example.com", "password": "another password"})
    assert r.status_code == 409 and r.json()["code"] == "username_taken"


def test_close_account_tells_plugins(client, plugins_config):
    from db_crypto import decrypt_value
    plugins_config([example_plugin(subscriptions=[{"event": "user.deleted", "mode": "async"}])])
    http = client()
    assert http.request("DELETE", "/api/v2/account", json={"password": PASSWORD}).status_code == 204
    with shared_db.connection() as conn:
        rows = conn.execute("SELECT envelope FROM plugin_outbox WHERE event = 'user.deleted'").fetchall()
    data = json.loads(decrypt_value(rows[-1][0]))["data"]
    assert data == {"user_id": http.user_id, "deleted_by": "self"}


def test_account_routes_need_a_session():
    http = TestClient(main.app)
    assert http.get("/api/v2/account").status_code == 401
    assert http.request("DELETE", "/api/v2/account", json={"password": "x"}).status_code == 401


# ---- F-17: a refused registration is a clean problem -------------------------------------

def _register(username="bob", email="bob@example.com", password="a good password"):
    return TestClient(main.app).post("/api/register-user", json={
        "username": username, "email": email, "password": password})


def test_registration_success_is_200(shared_db_path, db_encryption_key, bifrost_off):
    r = _register()
    assert r.status_code == 200 and r.json()["success"] is True and r.json()["user_id"]


def test_taken_username_is_409(registered_user):
    registered_user(username="bob")
    r = _register()
    assert r.status_code == 409 and r.json()["code"] == "username_taken"
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["detail"]["reasons"]


def test_bad_fields_are_422_with_every_reason(shared_db_path, db_encryption_key, bifrost_off):
    r = _register(email="nope", password="x")
    assert r.status_code == 422 and r.json()["code"] == "registration_refused"
    assert len(r.json()["detail"]["reasons"]) == 2


def test_an_internal_failure_is_500_with_a_reference_only(shared_db_path, db_encryption_key,
                                                          bifrost_off, monkeypatch):
    import user_management

    def boom(*a, **k):
        raise RuntimeError("SELECT secret FROM /var/lib/whatever")
    monkeypatch.setattr(user_management, "_username_taken", boom)
    r = _register()
    assert r.status_code == 500 and r.json()["code"] == "registration_failed"
    assert r.json()["detail"]["reference"] and "secret" not in r.text and "RuntimeError" not in r.text


def test_login_has_no_token_field():
    from user_models import LoginUserResponse
    assert "jwt_token" not in LoginUserResponse.model_fields
