"""Redeemable hold links (CORE-08) and registration's async half (CORE-09)."""

import json
import sqlite3
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import holds
import main
import shared_db
import user_management
from conftest import example_plugin
from db_crypto import decrypt_value
from plugins import delivery, redemption
from plugins.delivery import DeliveryResult
from user_models import LoginUserRequest, RegisterUserRequest


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def env(shared_db_path, db_encryption_key, bifrost_off, plugins_config, monkeypatch):
    """A verifier owning a redeemable hold, and a bystander also listening to user.registered."""
    plugins_config([
        example_plugin(name="verifier", owns_holds=["example_hold"], subscriptions=[
            {"event": "user.registration.requested", "mode": "sync"},
            {"event": "user.registered", "mode": "async"},
            {"event": "user.hold.lifted", "mode": "async"},
        ]),
        example_plugin(name="bystander", owns_holds=["other_hold"], subscriptions=[
            {"event": "user.registered", "mode": "async"},
        ]),
    ])
    answer = {"decision": "allow", "holds": [
        {"name": "example_hold", "message": "Check your inbox.", "redeemable": True}]}
    monkeypatch.setattr(delivery, "deliver", lambda *a, **k: DeliveryResult(
        True, 200, json.dumps(answer).encode(), None, 0))
    return shared_db_path


def register(username="alice"):
    response = user_management.register_user(RegisterUserRequest(
        username=username, email=f"{username}@example.com", password="pw-123456"))
    assert response.success, response
    return response


def outbox_envelopes(db, event):
    with sqlite3.connect(db) as conn:
        found = conn.execute("SELECT plugin, envelope FROM plugin_outbox WHERE event = ? ORDER BY id",
                             (event,)).fetchall()
    return {plugin: json.loads(decrypt_value(env)) for plugin, env in found}


def token_from(url):
    return parse_qs(urlsplit(url).query)["redeem"][0]


def redeem_link_for(db):
    return outbox_envelopes(db, "user.registered")["verifier"]["data"]["redeem_links"]["example_hold"]


# ---- registration: links and the user.registered event -----------------------

def test_registration_enqueues_user_registered_with_the_link_for_its_owner_only(env):
    response = register()
    envelopes = outbox_envelopes(env, "user.registered")
    assert set(envelopes) == {"verifier", "bystander"}

    link = envelopes["verifier"]["data"]["redeem_links"]["example_hold"]
    assert link.startswith("https://app.example.com/?redeem=")
    assert envelopes["bystander"]["data"]["redeem_links"] == {}
    assert envelopes["bystander"]["data"]["holds"] == [{"name": "example_hold", "owner": "verifier"}]
    assert envelopes["verifier"]["data"]["user_id"] == response.user_id
    assert "password" not in json.dumps(envelopes)


def test_only_the_token_hash_is_stored(env):
    register()
    token = token_from(redeem_link_for(env))
    with sqlite3.connect(env) as conn:
        stored = conn.execute("SELECT token_hash FROM hold_redemptions").fetchall()
    assert len(stored) == 1 and token not in stored[0][0]


def test_non_redeemable_holds_get_no_link(env, monkeypatch):
    answer = {"decision": "allow", "holds": [{"name": "example_hold"}]}
    monkeypatch.setattr(delivery, "deliver", lambda *a, **k: DeliveryResult(
        True, 200, json.dumps(answer).encode(), None, 0))
    register()
    assert outbox_envelopes(env, "user.registered")["verifier"]["data"]["redeem_links"] == {}


# ---- redeeming --------------------------------------------------------------

def test_redeem_lifts_the_hold_once(env):
    user_id = register().user_id
    token = token_from(redeem_link_for(env))

    result = redemption.redeem(token)
    assert result.ok and result.hold == "example_hold" and result.remaining_holds == []
    assert holds.get_holds(user_id) == []
    assert user_management.login_user(LoginUserRequest(username="alice", password="pw-123456")).authenticated

    assert redemption.redeem(token).ok is False


def test_redeem_emits_hold_lifted_with_lifted_by_redemption(env):
    register()
    redemption.redeem(token_from(redeem_link_for(env)))
    lifted = outbox_envelopes(env, "user.hold.lifted")
    assert set(lifted) == {"verifier"}
    assert lifted["verifier"]["data"]["lifted_by"] == "redemption"
    assert lifted["verifier"]["data"]["remaining_holds"] == []


def test_redeem_reports_remaining_holds(env):
    user_id = register().user_id
    holds.place_hold(user_id, "other_hold", "bystander", "You're on the waitlist.")
    result = redemption.redeem(token_from(redeem_link_for(env)))
    assert result.ok
    assert result.remaining_holds == [{"name": "other_hold", "message": "You're on the waitlist."}]


def test_expired_unknown_and_oversized_tokens_fail_alike(env):
    register()
    token = token_from(redeem_link_for(env))
    with shared_db.connection() as conn:
        conn.execute("UPDATE hold_redemptions SET expires_at = 0")
    assert redemption.redeem(token) == redemption.INVALID
    assert redemption.redeem("never-issued") == redemption.INVALID
    assert redemption.redeem("x" * 1000) == redemption.INVALID
    assert redemption.redeem("") == redemption.INVALID


def test_minting_again_invalidates_the_unused_earlier_link(env):
    user_id = register().user_id
    old = token_from(redeem_link_for(env))
    with shared_db.connection() as conn:
        new = token_from(redemption.mint(user_id, "example_hold", 48, conn))
    assert redemption.redeem(old).ok is False
    assert redemption.redeem(new).ok is True


def test_web_url_is_required_when_plugins_are_enabled(plugins_config, monkeypatch):
    monkeypatch.delenv("AFTERCARE_WEB_URL")
    state = plugins_config([])
    assert any("AFTERCARE_WEB_URL" in e for e in state.errors)


@pytest.mark.parametrize("value", ["app.example.com", "ftp://app.example.com", "https://app.example.com/?x=1"])
def test_web_url_must_be_a_plain_http_origin(monkeypatch, value):
    monkeypatch.setenv("AFTERCARE_WEB_URL", value)
    assert redemption.web_url_problem()


# ---- the public route -------------------------------------------------------

def post_redeem(token):
    return TestClient(main.app).post("/api/holds/redeem", json={"token": token})


def test_route_redeems_and_answers_generically(env):
    register()
    token = token_from(redeem_link_for(env))

    first = post_redeem(token)
    assert first.status_code == 200
    assert first.json() == {"success": True, "message": main.REDEEM_DONE, "remaining_holds": []}

    again = post_redeem(token)
    unknown = post_redeem("never-issued")
    assert again.json() == unknown.json() == {
        "success": False, "message": main.REDEEM_INVALID, "remaining_holds": []}


def test_route_with_remaining_holds(env):
    user_id = register().user_id
    holds.place_hold(user_id, "other_hold", "bystander", "Waitlist.")
    body = post_redeem(token_from(redeem_link_for(env))).json()
    assert body["message"] == main.REDEEM_MORE
    assert body["remaining_holds"] == [{"name": "other_hold", "message": "Waitlist.", "resendable": False}]


def test_route_is_inert_when_plugins_are_disabled(shared_db_path):
    assert post_redeem("anything").json()["success"] is False


def test_route_is_rate_limited(shared_db_path):
    statuses = [post_redeem("never-issued").status_code for _ in range(11)]
    assert statuses[:10] == [200] * 10 and statuses[10] == 429
