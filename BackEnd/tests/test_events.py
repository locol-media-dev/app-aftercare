"""Event catalogue and envelopes (CORE-02): shape, and per-recipient filtering."""

import json
from types import SimpleNamespace

import pytest

from plugins.events import (
    CATALOGUE, HoldRef, RegistrationRequested, UserRegistered, build_envelope,
)

PASSWORD = "hunter2-correct-horse"


def recipient(sensitive=(), holds=()):
    return SimpleNamespace(sensitive_fields=frozenset(sensitive), owns_holds=frozenset(holds))


def requested():
    return RegistrationRequested(username="alice", email="alice@example.com", password=PASSWORD)


def test_envelope_shape():
    envelope = build_envelope("user.registration.requested", requested(), recipient())
    assert set(envelope) == {"event", "version", "delivery_id", "occurred_at", "data"}
    assert envelope["event"] == "user.registration.requested"
    assert envelope["version"] == CATALOGUE["user.registration.requested"].version
    assert envelope["occurred_at"].endswith("+00:00")


def test_password_absent_unless_opted_in_and_revealed():
    not_opted = build_envelope("user.registration.requested", requested(), recipient(),
                               reveal_sensitive=True)
    assert "password" not in not_opted["data"]

    opted_but_not_revealed = build_envelope("user.registration.requested", requested(),
                                            recipient(sensitive={"password"}))
    assert "password" not in opted_but_not_revealed["data"]

    opted = build_envelope("user.registration.requested", requested(),
                           recipient(sensitive={"password"}), reveal_sensitive=True)
    assert opted["data"]["password"] == PASSWORD


def test_payload_never_prints_the_password():
    payload = requested()
    assert PASSWORD not in repr(payload)
    assert PASSWORD not in str(payload)
    assert PASSWORD not in payload.model_dump_json()
    assert PASSWORD not in json.dumps(payload.model_dump(mode="json"))


def test_redeem_links_are_scoped_to_the_recipients_holds():
    data = UserRegistered(
        user_id="u1", username="alice", email="alice@example.com",
        holds=[HoldRef(name="mine", owner="p1"), HoldRef(name="theirs", owner="p2")],
        redeem_links={"mine": "https://app/?redeem=a", "theirs": "https://app/?redeem=b"},
    )
    envelope = build_envelope("user.registered", data, recipient(holds={"mine"}))
    assert envelope["data"]["redeem_links"] == {"mine": "https://app/?redeem=a"}
    # The holds list itself is not secret: every recipient sees which holds exist.
    assert [h["name"] for h in envelope["data"]["holds"]] == ["mine", "theirs"]


def test_wrong_payload_type_is_refused():
    with pytest.raises(TypeError):
        build_envelope("user.registered", requested(), recipient())


def test_every_catalogue_entry_is_consistent():
    for spec in CATALOGUE.values():
        assert spec.modes and spec.modes <= {"sync", "async"}
        assert spec.sensitive_fields <= set(spec.payload.model_fields)
        if spec.sensitive_fields:
            # Sensitive fields are only ever revealed on sync calls (never persisted).
            assert spec.modes == {"sync"}
