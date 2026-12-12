"""Async event outbox (CORE-05): durable enqueue, delivery, retry, dead-lettering, purge."""

import asyncio
import json
import sqlite3
import time

import pytest

import shared_db
from conftest import example_plugin
from db_crypto import decrypt_value
from plugins import delivery, outbox
from plugins.delivery import DeliveryResult
from plugins.events import UserRegistered

ASYNC_SUB = [{"event": "user.registered", "mode": "async"}]


@pytest.fixture
def env(shared_db_path, db_encryption_key, plugins_config, monkeypatch):
    plugins_config([
        example_plugin(name="first", subscriptions=ASYNC_SUB),
        example_plugin(name="second", subscriptions=ASYNC_SUB),
    ])
    outcome, sent = {}, []

    def fake_deliver(plugin, event, delivery_id, body, timeout_seconds):
        sent.append((plugin.name, delivery_id, body))
        if outcome.get(plugin.name, "ok") == "ok":
            return DeliveryResult(True, 200, b"", None, 1)
        return DeliveryResult(False, 503, b"", "http_error", 1)

    monkeypatch.setattr(delivery, "deliver", fake_deliver)
    return {"db": shared_db_path, "outcome": outcome, "sent": sent}


def payload(user_id="u1"):
    return UserRegistered(user_id=user_id, username="alice", email="alice@example.com")


def emit(data=None):
    with shared_db.connection() as conn:
        return outbox.enqueue("user.registered", data or payload(), conn)


def rows(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT plugin, status, attempts, next_attempt_at, envelope, delivery_id, last_error "
            "FROM plugin_outbox ORDER BY id").fetchall()


def test_enqueue_writes_one_encrypted_row_per_subscriber(env):
    assert emit() == 2
    stored = rows(env["db"])
    assert [r[0] for r in stored] == ["first", "second"]
    assert all(r[1] == "pending" for r in stored)
    for row in stored:
        assert "alice@example.com" not in row[4]        # encrypted at rest
        envelope = json.loads(decrypt_value(row[4]))
        assert envelope["event"] == "user.registered"
        assert envelope["data"]["email"] == "alice@example.com"
        assert envelope["delivery_id"] == row[5]


def test_enqueue_rolls_back_with_the_action(env):
    with pytest.raises(RuntimeError):
        with shared_db.connection() as conn:
            outbox.enqueue("user.registered", payload(), conn)
            raise RuntimeError("the registration failed after enqueue")
    assert rows(env["db"]) == []


def test_enqueue_is_a_no_op_when_disabled(env, monkeypatch):
    monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED")
    assert emit() == 0
    assert rows(env["db"]) == []


def test_sensitive_fields_can_never_be_stored(env, monkeypatch):
    from plugins import events

    real = events.build_envelope

    def leaky(*args, **kwargs):
        envelope = real(*args, **kwargs)
        envelope["data"]["password"] = "oops"
        return envelope

    monkeypatch.setattr(outbox, "build_envelope", leaky)
    # user.registered carries no sensitive fields, so pretend it did: the guard must
    # then refuse the leaked password build_envelope (patched above) let through.
    spec = events.CATALOGUE["user.registered"]
    monkeypatch.setitem(events.CATALOGUE, "user.registered",
                        events.EventSpec(spec.name, spec.version, spec.modes, spec.payload, frozenset({"password"})))
    with pytest.raises(RuntimeError, match="sensitive"):
        emit()
    assert rows(env["db"]) == []


def test_success_marks_delivered_and_sends_the_stored_envelope(env):
    emit()
    assert outbox.process_due() == 2
    stored = rows(env["db"])
    assert [(r[1], r[2]) for r in stored] == [("delivered", 1), ("delivered", 1)]
    plugin, delivery_id, body = env["sent"][0]
    assert body.decode() == decrypt_value(stored[0][4])
    assert delivery_id == stored[0][5]


def test_failure_backs_off_and_keeps_the_delivery_id(env):
    env["outcome"]["first"] = "fail"
    emit()
    now = time.time()
    outbox.process_due(now)
    first = rows(env["db"])[0]
    assert first[1] == "pending" and first[2] == 1 and first[6] == "http_error (503)"
    assert first[3] == pytest.approx(now + outbox.BACKOFF_SECONDS[0], abs=2)

    env["sent"].clear()
    assert outbox.process_due(now + 10) == 0                  # not due yet
    outbox.process_due(now + outbox.BACKOFF_SECONDS[0] + 1)
    assert env["sent"][0][1] == first[5]                       # same delivery_id on retry
    second = rows(env["db"])[0]
    assert second[2] == 2
    assert second[3] == pytest.approx(time.time() + outbox.BACKOFF_SECONDS[1], abs=2)


def test_dead_after_max_attempts(env, monkeypatch, capsys):
    monkeypatch.setenv("AFTERCARE_PLUGINS_MAX_ATTEMPTS", "2")
    env["outcome"]["first"] = "fail"
    emit()
    outbox.process_due()
    outbox.process_due(time.time() + 10_000)
    assert rows(env["db"])[0][1] == "dead"
    assert "is dead after 2 attempts" in capsys.readouterr().out


def test_a_failing_plugin_is_not_hammered_within_one_poll(env):
    env["outcome"]["first"] = "fail"
    for i in range(3):
        emit(payload(user_id=f"u{i}"))
    outbox.process_due()
    first_attempts = [s for s in env["sent"] if s[0] == "first"]
    second_attempts = [s for s in env["sent"] if s[0] == "second"]
    assert len(first_attempts) == 1          # the other two wait for the next poll
    assert len(second_attempts) == 3         # a healthy plugin is unaffected


def test_rows_left_delivering_by_a_crash_are_recovered(env):
    emit()
    with shared_db.connection() as conn:
        conn.execute("UPDATE plugin_outbox SET status = 'delivering'")
    assert outbox.process_due() == 0         # in-flight rows are not picked up twice
    assert outbox.recover() == 2
    assert outbox.process_due() == 2


def test_plugin_removed_from_config_goes_dead(env, plugins_config):
    emit()
    plugins_config([example_plugin(name="second", subscriptions=ASYNC_SUB)])
    outbox.process_due()
    assert [(r[0], r[1]) for r in rows(env["db"])] == [("first", "dead"), ("second", "delivered")]


def test_undecryptable_envelope_goes_dead(env):
    emit()
    with shared_db.connection() as conn:
        conn.execute("UPDATE plugin_outbox SET envelope = 'gAAAA-not-a-token' WHERE plugin = 'first'")
    outbox.process_due()
    assert rows(env["db"])[0][1] == "dead" and rows(env["db"])[0][6] == "undecryptable"


def test_purge_removes_old_finished_rows_only(env, monkeypatch):
    monkeypatch.setenv("AFTERCARE_PLUGINS_OUTBOX_RETENTION_DAYS", "30")
    env["outcome"]["second"] = "fail"
    emit()
    outbox.process_due()                      # first: delivered, second: pending
    later = time.time() + 31 * 86400
    assert outbox.purge(later) == 1
    assert [r[0] for r in rows(env["db"])] == ["second"]


def test_backoff_schedule_caps_at_the_last_step():
    assert [outbox.backoff_seconds(n) for n in (1, 2, 5, 6, 20)] == [30, 120, 21600, 21600, 21600]


# ---- periodic housekeeping on the loop (stuck-run expiry, L-18) ----------------------

def test_periodic_jobs_run_when_due_and_not_before(monkeypatch):
    monkeypatch.setattr(outbox, "_PERIODIC", [])
    calls = []
    outbox.register_periodic("count", 60, lambda: calls.append(1) or 1)
    asyncio.run(outbox.run_periodic(now=1000.0))
    asyncio.run(outbox.run_periodic(now=1030.0))     # not due yet
    asyncio.run(outbox.run_periodic(now=1061.0))
    assert len(calls) == 2


def test_registering_a_name_again_replaces_the_job(monkeypatch):
    monkeypatch.setattr(outbox, "_PERIODIC", [])
    outbox.register_periodic("job", 60, lambda: 0)
    outbox.register_periodic("job", 30, lambda: 0)
    assert [(name, every) for name, every, _fn, _last in outbox._PERIODIC] == [("job", 30.0)]


def test_a_failing_job_is_logged_and_does_not_stop_the_others(monkeypatch, capsys):
    monkeypatch.setattr(outbox, "_PERIODIC", [])
    ran = []

    def broken():
        raise RuntimeError("secret detail")

    outbox.register_periodic("broken", 60, broken)
    outbox.register_periodic("fine", 60, lambda: ran.append(1) or 0)
    asyncio.run(outbox.run_periodic(now=1000.0))
    assert ran == [1]
    out = capsys.readouterr().out
    assert "[ERROR] [PLUGINS] broken: RuntimeError" in out and "secret detail" not in out
