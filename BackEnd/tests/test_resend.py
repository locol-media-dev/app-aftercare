"""Resend a hold link from the login screen (CORE-14)."""

import json
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import holds
import main
import shared_db
import user_management
from conftest import example_plugin
from db_crypto import decrypt_value
from plugins import delivery, redemption, resend
from plugins.delivery import DeliveryResult
from user_models import LoginUserRequest, RegisterUserRequest

PASSWORD = "correct-horse-battery"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


def _configure(plugins_config, owner_subscribes=True):
    subs = [
        {"event": "user.registration.requested", "mode": "sync"},
        {"event": "user.registered", "mode": "async"},
    ]
    if owner_subscribes:
        subs.append({"event": "user.hold.link_reissued", "mode": "async"})
    plugins_config([
        example_plugin(name="verifier", owns_holds=["example_hold"], subscriptions=subs),
        # Subscribes to the reissue event but owns a different hold: must never get it.
        example_plugin(name="bystander", owns_holds=["other_hold"], subscriptions=[
            {"event": "user.hold.link_reissued", "mode": "async"}]),
    ])


@pytest.fixture
def env(shared_db_path, db_encryption_key, bifrost_off, plugins_config, monkeypatch):
    _configure(plugins_config)
    answer = {"decision": "allow", "holds": [
        {"name": "example_hold", "message": "Check your inbox.", "redeemable": True, "redeem_ttl_hours": 24}]}
    monkeypatch.setattr(delivery, "deliver", lambda *a, **k: DeliveryResult(
        True, 200, json.dumps(answer).encode(), None, 0))
    return shared_db_path


def register_and_login(username="alice"):
    registered = user_management.register_user(RegisterUserRequest(
        username=username, email=f"{username}@example.com", password=PASSWORD))
    assert registered.success, registered
    login = user_management.login_user(LoginUserRequest(username=username, password=PASSWORD))
    return registered.user_id, login


def outbox(db, event):
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT plugin, envelope FROM plugin_outbox WHERE event = ? ORDER BY id",
                            (event,)).fetchall()
    return [(plugin, json.loads(decrypt_value(env))) for plugin, env in rows]


def token_of(url):
    return parse_qs(urlsplit(url).query)["redeem"][0]


def post(hold_session, hold="example_hold"):
    return TestClient(main.app).post("/api/holds/resend-link",
                                     json={"hold_session": hold_session, "hold": hold}).json()


# ---- the login response ------------------------------------------------------

def test_held_login_offers_a_session_and_marks_resendable_holds(env):
    user_id, login = register_and_login()
    holds.place_hold(user_id, "other_hold", "bystander", "Waitlist.")
    login = user_management.login_user(LoginUserRequest(username="alice", password=PASSWORD))
    assert login.authenticated is False and login.hold_session
    flags = {h.name: h.resendable for h in login.holds}
    assert flags == {"example_hold": True, "other_hold": False}


def test_wrong_password_gets_no_session_and_reveals_nothing(env):
    register_and_login()
    wrong = user_management.login_user(LoginUserRequest(username="alice", password="nope-nope-nope"))
    unknown = user_management.login_user(LoginUserRequest(username="nobody", password="nope-nope-nope"))
    assert wrong.hold_session is None
    assert wrong.model_dump_json() == unknown.model_dump_json()


def test_no_session_when_the_owner_cannot_send(shared_db_path, db_encryption_key, bifrost_off,
                                               plugins_config, monkeypatch):
    _configure(plugins_config, owner_subscribes=False)
    answer = {"decision": "allow", "holds": [{"name": "example_hold", "redeemable": True}]}
    monkeypatch.setattr(delivery, "deliver", lambda *a, **k: DeliveryResult(
        True, 200, json.dumps(answer).encode(), None, 0))
    _, login = register_and_login()
    assert login.hold_session is None
    assert login.holds[0].resendable is False


# ---- reissue ------------------------------------------------------------------

def test_reissue_mints_a_new_link_for_the_owner_only(env):
    _, login = register_and_login()
    [(_, registered)] = [r for r in outbox(env, "user.registered") if r[0] == "verifier"]
    old_token = token_of(registered["data"]["redeem_links"]["example_hold"])

    body = post(login.hold_session)
    assert body["success"] is True
    assert body["message"] == "We've sent a new link to a•••@example.com."

    sent = outbox(env, "user.hold.link_reissued")
    assert [plugin for plugin, _ in sent] == ["verifier"]          # never the bystander
    new_token = token_of(sent[0][1]["data"]["redeem_links"]["example_hold"])
    assert redemption.redeem(old_token).ok is False
    assert redemption.redeem(new_token).ok is True


def test_reissue_keeps_the_original_ttl(env):
    _, login = register_and_login()
    post(login.hold_session)
    with sqlite3.connect(env) as conn:
        ttls = [row[0] for row in conn.execute(
            "SELECT ttl_hours FROM hold_redemptions ORDER BY created_at")]
    assert ttls == [24, 24]


@pytest.mark.parametrize("make_session", [
    lambda login: "not-a-session",
    lambda login: "",
    lambda login: "x" * 1000,
])
def test_bad_sessions_are_expired(env, make_session):
    _, login = register_and_login()
    assert post(make_session(login)) == {"success": False, "message": main.RESEND_EXPIRED}


def test_expired_session(env):
    _, login = register_and_login()
    with shared_db.connection() as conn:
        conn.execute("UPDATE hold_sessions SET expires_at = ?", (time.time() - 1,))
    assert post(login.hold_session)["message"] == main.RESEND_EXPIRED


def test_lifted_hold_or_other_hold_is_expired(env):
    user_id, login = register_and_login()
    assert post(login.hold_session, hold="other_hold")["message"] == main.RESEND_EXPIRED
    holds.lift_hold(user_id, "example_hold")
    assert post(login.hold_session)["message"] == main.RESEND_EXPIRED


def test_a_session_only_works_for_its_own_account(env):
    _, alice = register_and_login("alice")
    bob_id, _ = register_and_login("bob")
    post(alice.hold_session)
    bob_links = [env_ for _, env_ in outbox(env, "user.hold.link_reissued") if env_["data"]["user_id"] == bob_id]
    assert bob_links == []


def test_daily_limit(env):
    _, login = register_and_login()
    for _ in range(resend.MAX_LOGIN_REISSUES_PER_DAY):
        assert post(login.hold_session)["success"] is True
    main.limiter.reset()
    assert post(login.hold_session) == {"success": False, "message": main.RESEND_LIMITED}


def test_registration_and_plugin_links_do_not_count_towards_the_limit(env):
    user_id, login = register_and_login()
    with shared_db.connection() as conn:
        for _ in range(5):
            redemption.mint(user_id, "example_hold", 48, conn, issued_by="plugin")
    assert post(login.hold_session)["success"] is True


def test_unavailable_when_owner_stops_subscribing(env, plugins_config):
    user_id, login = register_and_login()
    [(_, registered)] = [r for r in outbox(env, "user.registered") if r[0] == "verifier"]
    old_token = token_of(registered["data"]["redeem_links"]["example_hold"])
    _configure(plugins_config, owner_subscribes=False)
    assert post(login.hold_session) == {"success": False, "message": main.RESEND_UNAVAILABLE}
    assert redemption.redeem(old_token).ok is True                     # untouched


def test_route_is_rate_limited(env):
    statuses = [TestClient(main.app).post("/api/holds/resend-link",
                                          json={"hold_session": "x", "hold": "example_hold"}).status_code
                for _ in range(6)]
    assert statuses[:5] == [200] * 5 and statuses[5] == 429


def test_route_is_inert_when_plugins_are_disabled(shared_db_path):
    assert post("anything") == {"success": False, "message": main.RESEND_EXPIRED}


def test_mask_email():
    assert resend.mask_email("alice@example.com") == "a•••@example.com"
    assert resend.mask_email("not-an-address") == "•••"


# ---- schema migration -----------------------------------------------------------

def test_columns_are_added_to_an_existing_table_once(tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE hold_redemptions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                        hold TEXT NOT NULL, expires_at REAL NOT NULL, used_at TEXT)""")
        conn.execute("INSERT INTO hold_redemptions VALUES ('h', 'u', 'x', 1, NULL)")
    monkeypatch.setattr(shared_db, "SHARED_DB_PATH", str(path))
    shared_db.init_shared_schema()
    shared_db.init_shared_schema()
    with sqlite3.connect(path) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(hold_redemptions)")]
        assert conn.execute("SELECT ttl_hours, created_at, issued_by FROM hold_redemptions").fetchall() == [(None, None, None)]
    assert columns.count("ttl_hours") == 1 and "issued_by" in columns


# ---- owner-only delivery validation ----------------------------------------------

def test_owner_only_event_requires_owned_holds(plugins_config):
    state = plugins_config([example_plugin(name="nobody", subscriptions=[
        {"event": "user.hold.link_reissued", "mode": "async"}])])
    assert any("owns_holds" in e for e in state.errors)
