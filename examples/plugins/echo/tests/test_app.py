# SPDX-License-Identifier: Apache-2.0
"""Echo against the published conformance fixtures. No running core, no real keys."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).resolve().parents[4] / "plugin-contract" / "fixtures"


@pytest.fixture
def client(tmp_path, monkeypatch):
    fixture = json.loads((FIXTURES / "deliveries" / "user.registered.valid.json").read_text())
    secret_file = tmp_path / "echo.signing"
    secret_file.write_text(fixture["signing_secret"])
    monkeypatch.setenv("ECHO_SIGNING_SECRET_FILE", str(secret_file))

    import app
    import verify

    app._secret.cache_clear()
    app._seen.clear()
    # Fixtures are signed at a fixed moment; check them at the time they declare.
    monkeypatch.setattr(verify.time, "time", lambda: fixture["verify_at"])
    return TestClient(app.app)


def send(client, name):
    fixture = json.loads((FIXTURES / "deliveries" / name).read_text())
    return client.post("/hook", content=fixture["body"].encode(), headers=fixture["headers"]), fixture


@pytest.mark.parametrize("name", sorted(p.name for p in (FIXTURES / "deliveries").glob("*.json")))
def test_fixtures_are_accepted_or_refused_as_documented(client, name):
    response, fixture = send(client, name)
    ok = fixture["expect"]["signature_valid"] and fixture["expect"]["contract_compatible"]
    assert response.status_code == (200 if ok else 401)


def test_sync_decision_follows_mode(client, monkeypatch):
    monkeypatch.setenv("ECHO_MODE", "reject")
    response, _ = send(client, "user.registration.requested.valid.json")
    assert response.json()["decision"] == "reject"

    monkeypatch.setenv("ECHO_MODE", "hold")
    hold = send(client, "user.registration.requested.valid.json")[0].json()["holds"][0]
    assert hold["name"] == "example_hold" and hold["redeemable"] is True


def test_password_is_redacted_in_the_log(client, capsys):
    send(client, "user.registration.requested.valid.json")
    out = capsys.readouterr().out
    assert "<redacted>" in out and "correct horse" not in out


def test_duplicate_async_delivery_is_ignored(client, capsys):
    send(client, "user.registered.valid.json")
    send(client, "user.registered.valid.json")
    assert "duplicate, ignored" in capsys.readouterr().out


def test_llm_status_answers_ready_with_a_model(client):
    response, _ = send(client, "llm.status.valid.json")
    assert response.status_code == 200
    answer = response.json()
    assert answer["ready"] is True and answer["accepts_user"] is True
    assert answer["models"][0]["id"] == "echo"


def test_llm_status_can_say_not_ready(client, monkeypatch):
    monkeypatch.setenv("ECHO_LLM_READY", "false")
    response, _ = send(client, "llm.status.valid.json")
    assert response.json()["ready"] is False and response.json()["message"]


def test_llm_generate_echoes_without_logging_the_prompt(client, capsys):
    response, fixture = send(client, "llm.generate.valid.json")
    prompt = json.loads(fixture["body"])["data"]["prompt"]
    text = response.json()["text"]
    assert text.startswith("<p>") and "series"[::-1] in text
    assert prompt not in capsys.readouterr().out
