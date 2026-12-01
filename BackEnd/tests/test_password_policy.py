"""Baseline password rule (CORE-13): configurable lengths plus the fixed 72-byte limit."""

import json

import pytest

import password_policy
import user_management
from conftest import example_plugin
from plugins import delivery
from plugins.delivery import DeliveryResult
from user_models import RegisterUserRequest


def configure(monkeypatch, min_length=None, max_length=None):
    for name, value in (("AFTERCARE_PASSWORD_MIN_LENGTH", min_length), ("AFTERCARE_PASSWORD_MAX_LENGTH", max_length)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, str(value))
    password_policy.limits.cache_clear()


# ---- the rule ---------------------------------------------------------------

@pytest.mark.parametrize("password, expected", [
    ("a" * 5, ["Use at least 6 characters."]),
    ("a" * 6, []),
    ("a" * 64, []),
    ("a" * 65, ["Use at most 64 characters."]),
    ("", [password_policy.EMPTY]),
    ("        ", [password_policy.EMPTY]),
])
def test_defaults(password, expected):
    assert password_policy.problems(password) == expected


def test_characters_are_counted_after_nfkc():
    # "é" written as e + combining accent is 2 code points, 1 after NFKC.
    decomposed = "e\u0301" * 6
    assert password_policy.problems(decomposed) == []
    assert password_policy.problems("e\u0301" * 5) == ["Use at least 6 characters."]


def test_byte_limit_applies_within_the_character_limit():
    emoji = "\U0001F600" * 30          # 30 characters, 120 bytes
    assert password_policy.problems(emoji) == [password_policy.TOO_MANY_BYTES]
    assert password_policy.problems("é" * 36) == []           # 72 bytes exactly
    assert password_policy.problems("é" * 37) == [password_policy.TOO_MANY_BYTES]


def test_overrides(monkeypatch):
    configure(monkeypatch, 12, 20)
    assert password_policy.problems("a" * 11) == ["Use at least 12 characters."]
    assert password_policy.problems("a" * 21) == ["Use at most 20 characters."]
    assert password_policy.problems("a" * 15) == []


def test_byte_limit_still_applies_when_max_is_above_72(monkeypatch):
    configure(monkeypatch, 8, 100)
    assert password_policy.problems("a" * 80) == [password_policy.TOO_MANY_BYTES]


@pytest.mark.parametrize("min_length, max_length", [
    ("abc", None), ("0", None), (None, "2000"), ("20", "10"), ("8.5", None), ("-1", "5"),
])
def test_invalid_settings_fall_back_to_defaults(monkeypatch, capsys, min_length, max_length):
    configure(monkeypatch, min_length, max_length)
    assert password_policy.limits() == (6, 64)
    assert "[ERROR] Password length settings are invalid" in capsys.readouterr().out


def test_only_one_setting_given(monkeypatch):
    configure(monkeypatch, min_length=10)
    assert password_policy.limits() == (10, 64)


def test_messages_never_contain_the_password():
    secret = "\U0001F600" * 30
    for message in password_policy.problems(secret) + password_policy.problems("short"):
        assert secret not in message and "short" not in message


# ---- in registration --------------------------------------------------------

def _register(password):
    return user_management.register_user(RegisterUserRequest(
        username="alice", email="alice@example.com", password=password))


def test_registration_reports_length_with_other_problems(shared_db_path, db_encryption_key, bifrost_off):
    response = user_management.register_user(RegisterUserRequest(
        username=" ", email="nope", password="short"))
    assert response.success is False
    assert "Use at least 6 characters." in response.reasons
    assert len(response.reasons) == 3


def test_over_72_bytes_is_a_reason_not_a_server_error(shared_db_path, db_encryption_key, bifrost_off, monkeypatch):
    def must_not_hash(password):
        raise AssertionError("bcrypt reached with a rejected password")

    monkeypatch.setattr(user_management, "_hash_password", must_not_hash)
    response = _register("\U0001F600" * 30)
    assert response.success is False
    assert response.error is None
    assert response.reasons == [password_policy.TOO_MANY_BYTES]


def test_rejected_password_never_reaches_a_plugin(shared_db_path, db_encryption_key, bifrost_off,
                                                   plugins_config, monkeypatch):
    plugins_config([example_plugin(name="checker", sensitive_fields=["password"])])
    sent = []
    monkeypatch.setattr(delivery, "deliver", lambda *a, **k: sent.append(a) or DeliveryResult(
        True, 200, json.dumps({"decision": "allow"}).encode(), None, 0))
    assert _register("short").success is False
    assert sent == []
    assert _register("long-enough-password").success is True
    assert len(sent) == 1
