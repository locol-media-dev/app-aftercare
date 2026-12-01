"""Synchronous decision hooks (CORE-04) with a fake delivery client.

The wire is covered by test_delivery.py. Here each plugin's answer is scripted, so the
tests are about aggregation, failure policy, ownership and sanitising.
"""

import json
import time

import pytest

from conftest import example_plugin
from plugins import delivery, hooks
from plugins.delivery import DeliveryResult
from plugins.events import RegistrationRequested

EVENT = "user.registration.requested"


@pytest.fixture
def scripted(monkeypatch):
    """Map plugin name -> answer (dict, raw bytes, "fail", or a callable). Records envelopes."""
    answers, sent = {}, {}

    def fake_deliver(plugin, event, delivery_id, body, timeout_seconds):
        sent[plugin.name] = json.loads(body)
        answer = answers.get(plugin.name, {"decision": "allow"})
        if callable(answer):
            answer = answer()
        if answer == "fail":
            return DeliveryResult(False, None, b"", "timeout", 0)
        raw = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return DeliveryResult(True, 200, raw, None, 0)

    monkeypatch.setattr(delivery, "deliver", fake_deliver)
    fake_deliver.answers, fake_deliver.sent = answers, sent
    return fake_deliver


def payload():
    return RegistrationRequested(username="alice", email="alice@example.com", password="pw-123")


def two_plugins(plugins_config, first=None, second=None):
    plugins_config([
        example_plugin(name="first", owns_holds=["first_hold"], **(first or {})),
        example_plugin(name="second", owns_holds=["second_hold"], **(second or {})),
    ])


def test_disabled_or_unsubscribed_is_allow_with_no_io(scripted, plugins_config, monkeypatch):
    monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED")
    assert hooks.run_decision_hook(EVENT, payload()) == hooks.ALLOW
    monkeypatch.setenv("AFTERCARE_PLUGINS_ENABLED", "true")
    plugins_config([])
    assert hooks.run_decision_hook(EVENT, payload()) == hooks.ALLOW
    assert scripted.sent == {}


def test_broken_config_is_unavailable(scripted, plugins_config):
    plugins_config([example_plugin(contract="^9.0")])
    decision = hooks.run_decision_hook(EVENT, payload())
    assert decision.allowed is False and decision.unavailable is True


def test_two_rejects_return_every_message(scripted, plugins_config):
    two_plugins(plugins_config)
    scripted.answers["first"] = {"decision": "reject", "messages": ["Too short", "No digits"]}
    scripted.answers["second"] = {"decision": "reject", "messages": ["Email domain not allowed", "Too short"]}
    decision = hooks.run_decision_hook(EVENT, payload())
    assert decision.allowed is False and decision.unavailable is False
    assert decision.messages == ["Too short", "No digits", "Email domain not allowed"]
    assert decision.holds == []


def test_allow_plus_hold_from_different_plugins(scripted, plugins_config):
    two_plugins(plugins_config)
    scripted.answers["first"] = {"decision": "allow"}
    scripted.answers["second"] = {"decision": "allow", "holds": [
        {"name": "second_hold", "message": "Check your inbox.", "redeemable": True, "redeem_ttl_hours": 500},
    ]}
    decision = hooks.run_decision_hook(EVENT, payload())
    assert decision.allowed is True
    [hold] = decision.holds
    assert (hold.name, hold.owner, hold.message, hold.redeemable) == ("second_hold", "second", "Check your inbox.", True)
    assert hold.redeem_ttl_hours == hooks.MAX_REDEEM_TTL_HOURS


def test_a_reject_discards_everyone_elses_holds(scripted, plugins_config):
    two_plugins(plugins_config)
    scripted.answers["first"] = {"decision": "reject", "messages": ["No"]}
    scripted.answers["second"] = {"decision": "allow", "holds": [{"name": "second_hold"}]}
    decision = hooks.run_decision_hook(EVENT, payload())
    assert decision.allowed is False and decision.holds == []


def test_unowned_hold_is_dropped_and_logged(scripted, plugins_config, capsys):
    two_plugins(plugins_config)
    scripted.answers["first"] = {"decision": "allow", "holds": [
        {"name": "second_hold"}, {"name": "first_hold", "message": "ok"}]}
    decision = hooks.run_decision_hook(EVENT, payload())
    assert [h.name for h in decision.holds] == ["first_hold"]
    assert "does not own" in capsys.readouterr().out


@pytest.mark.parametrize("bad_answer", [
    "fail", b"not json", b"[]", {"decision": "maybe"}, {"messages": ["no decision key"]},
])
def test_failure_with_deny_is_unavailable(scripted, plugins_config, bad_answer):
    plugins_config([example_plugin(name="first")])
    scripted.answers["first"] = bad_answer
    decision = hooks.run_decision_hook(EVENT, payload())
    assert decision.allowed is False and decision.unavailable is True
    assert decision.messages == []     # no plugin text, no plugin name


def test_failure_with_allow_counts_as_allow(scripted, plugins_config):
    plugins_config([example_plugin(name="first", subscriptions=[
        {"event": EVENT, "mode": "sync", "on_failure": "allow"}])])
    scripted.answers["first"] = "fail"
    assert hooks.run_decision_hook(EVENT, payload()) == hooks.ALLOW


def test_messages_are_sanitised_and_capped(scripted, plugins_config):
    plugins_config([example_plugin(name="first")])
    scripted.answers["first"] = {"decision": "reject", "messages":
                                 ["  two\nlines\x07 ", "x" * 1000, 42, ""] + [f"m{i}" for i in range(20)]}
    messages = hooks.run_decision_hook(EVENT, payload()).messages
    assert messages[0] == "two lines"
    assert len(messages[1]) == 300
    assert len(messages) == hooks.MAX_MESSAGES_PER_PLUGIN


def test_plugins_are_called_concurrently(scripted, plugins_config):
    two_plugins(plugins_config)

    def slow():
        time.sleep(0.5)
        return {"decision": "allow"}

    scripted.answers["first"] = scripted.answers["second"] = slow
    started = time.monotonic()
    assert hooks.run_decision_hook(EVENT, payload()).allowed
    assert time.monotonic() - started < 0.9


def test_budget_expiry_applies_on_failure(scripted, plugins_config, monkeypatch):
    monkeypatch.setenv("AFTERCARE_PLUGINS_SYNC_BUDGET_SECONDS", "0.3")
    two_plugins(plugins_config, second={"subscriptions": [
        {"event": EVENT, "mode": "sync", "on_failure": "allow"}]})

    def very_slow():
        time.sleep(1.0)
        return {"decision": "allow"}

    scripted.answers["second"] = very_slow
    started = time.monotonic()
    assert hooks.run_decision_hook(EVENT, payload()).allowed      # second: allow on failure
    assert time.monotonic() - started < 0.8

    scripted.answers["first"] = very_slow                        # first: deny on failure
    assert hooks.run_decision_hook(EVENT, payload()).unavailable


def test_password_reaches_only_the_opted_in_plugin(scripted, plugins_config):
    two_plugins(plugins_config, first={"sensitive_fields": ["password"]})
    hooks.run_decision_hook(EVENT, payload())
    assert scripted.sent["first"]["data"]["password"] == "pw-123"
    assert "password" not in scripted.sent["second"]["data"]


def test_password_is_not_logged(scripted, plugins_config, capsys):
    two_plugins(plugins_config, first={"sensitive_fields": ["password"]})
    scripted.answers["second"] = "fail"
    hooks.run_decision_hook(EVENT, payload())
    assert "pw-123" not in capsys.readouterr().out
