"""LLM-provider plugins (CORE-53, contract 1.3): config, status, selection, generation.

Generic throughout: the provider here is the "example-plugin" core's docs use. Core
must work the same whatever sits behind a provider.
"""

import asyncio
import json
import pathlib

import pytest

import llm_selection
from conftest import example_plugin
from plugins import delivery, llm_provider, registry
from plugins.delivery import DeliveryResult

PROMPT_MARKER = "SECRET-SURVEY-ANSWER-4711"


def provider_plugin(**overrides):
    entry = example_plugin(llm_provider={"timeout_seconds": 60, "default_when_ready": True})
    entry.pop("subscriptions")
    entry.update(overrides)
    return entry


class FakeProvider:
    """Stands in for delivery.deliver(): answers llm.status / llm.generate, records calls."""

    def __init__(self):
        self.status = {"ready": True, "accepts_user": True,
                       "models": [{"id": "example-model", "label": "Example model"},
                                  {"id": "other-model", "label": "Other model"}]}
        self.generate = {"text": "<p>Written by the provider.</p>"}
        self.fail = False
        self.calls = []

    def __call__(self, plugin, event, delivery_id, body, timeout_seconds, **kwargs):
        envelope = json.loads(body)
        self.calls.append({"event": event, "envelope": envelope, "timeout": timeout_seconds, **kwargs})
        if self.fail:
            return DeliveryResult(False, None, b"", "timeout", 1)
        answer = self.status if event == "llm.status" else self.generate
        return DeliveryResult(True, 200, json.dumps(answer).encode(), None, 1)

    def count(self, event):
        return sum(1 for c in self.calls if c["event"] == event)


@pytest.fixture
def provider(monkeypatch, plugins_config, registered_user):
    """A declared provider answering ready, and a user registered *after* the config is
    written (plugins on with no plugins.yaml would block registration)."""
    import db_manager

    fake = FakeProvider()
    monkeypatch.setattr(delivery, "deliver", fake)
    llm_provider.clear_cache()
    state = plugins_config([provider_plugin()])
    assert state.errors == (), state.errors
    fake.user_id = registered_user()
    db_manager.set_current_user(fake.user_id)
    yield fake
    db_manager.clear_current_user()
    llm_provider.clear_cache()


@pytest.fixture
def user_id(provider):
    return provider.user_id


def _choose(llm_id):
    from db_manager import get_db_connection
    conn = get_db_connection()
    conn.execute("INSERT INTO user_settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (llm_selection.SETTING_KEY, llm_id))
    conn.commit()
    conn.close()


# ---- plugins.yaml -------------------------------------------------------------

def test_provider_only_plugin_needs_no_subscriptions(plugins_config):
    state = plugins_config([provider_plugin()])
    assert state.errors == ()
    plugin = state.plugins[0]
    assert plugin.subscriptions == ()
    assert plugin.llm_provider.timeout_seconds == 60
    assert plugin.llm_provider.default_when_ready is True
    assert registry.get_llm_providers() == [plugin]


def test_default_when_ready_is_off_unless_declared(plugins_config):
    state = plugins_config([provider_plugin(llm_provider={})])
    assert state.errors == ()
    assert state.plugins[0].llm_provider.default_when_ready is False


@pytest.mark.parametrize("block, fragment", [
    ({"timeout_seconds": 500}, "timeout_seconds must be a number above 0 and at most 170"),
    ({"timeout_seconds": 0}, "timeout_seconds must be a number above 0"),
    ({"default_when_ready": "yes"}, "default_when_ready must be true or false"),
    ({"model": "x"}, "unknown keys ['model']"),
    ("on", "llm_provider must be a mapping"),
])
def test_bad_llm_provider_blocks_like_any_config_error(plugins_config, block, fragment):
    state = plugins_config([provider_plugin(llm_provider=block)])
    assert any(fragment in e for e in state.errors), state.errors
    assert registry.registration_blocked() is True


def test_ceiling_follows_the_request_timeout(plugins_config, monkeypatch):
    monkeypatch.setenv("AFTERCARE_LLM_REQUEST_TIMEOUT", "60")
    state = plugins_config([provider_plugin()])
    assert any("at most 50" in e for e in state.errors), state.errors


def test_provider_calls_cannot_be_subscribed_to(plugins_config):
    state = plugins_config([example_plugin(subscriptions=[
        {"event": "llm.generate", "mode": "sync", "timeout_seconds": 2}])])
    assert any("declare llm_provider instead" in e for e in state.errors), state.errors


def test_a_plugin_still_needs_subscriptions_or_a_provider(plugins_config):
    entry = example_plugin()
    entry.pop("subscriptions")
    state = plugins_config([entry])
    assert any("subscriptions must be a non-empty list" in e for e in state.errors)


# ---- off by default -------------------------------------------------------------

def test_plugins_off_means_default_and_no_calls(monkeypatch, user_db):
    monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED", raising=False)
    registry.reset()
    calls = []
    monkeypatch.setattr(delivery, "deliver", lambda *a, **k: calls.append(a))
    assert llm_selection.resolve_pipeline_llm_id() == "default"
    selection = llm_selection.get_selection()
    assert selection["llm_id"] == "default" and selection["provided_by"] is None
    assert selection["provider_message"] == ""
    assert llm_provider.provided_llms(user_db) == []
    assert calls == []


# ---- status ---------------------------------------------------------------------

def test_status_is_signed_minimal_and_cached(provider, user_id):
    first = llm_provider.provided_llms(user_id)
    second = llm_provider.provided_llms(user_id)
    assert first == second
    assert provider.count("llm.status") == 1
    data = provider.calls[0]["envelope"]["data"]
    assert set(data) == {"user_id", "username"} and data["user_id"] == user_id
    assert provider.calls[0]["timeout"] == llm_provider.STATUS_TIMEOUT_SECONDS
    models = first[0]["models"]
    assert [m["id"] for m in models] == ["plugin:example-plugin/example-model",
                                         "plugin:example-plugin/other-model"]


def test_bad_answers_and_messages_are_cleaned(provider, user_id):
    provider.status = {"ready": False, "accepts_user": True, "models": [{"id": "bad id!"}],
                       "message": "Sign in\nfirst <b>now</b>" + "x" * 400}
    listing = llm_provider.provided_llms(user_id)[0]
    assert listing["usable"] is False and listing["models"] == []
    assert "\n" not in listing["message"] and len(listing["message"]) <= 300


def test_unreachable_provider_is_not_usable(provider, user_id):
    provider.fail = True
    listing = llm_provider.provided_llms(user_id)[0]
    assert listing["reachable"] is False and listing["usable"] is False


# ---- selection --------------------------------------------------------------------

def test_ready_provider_becomes_the_default(provider):
    assert llm_selection.resolve_pipeline_llm_id() == "plugin:example-plugin/example-model"
    selection = llm_selection.get_selection()
    assert selection["auto_selected"] is True
    assert selection["provided_by"] == "example-plugin"
    assert selection["name"] == "Example model"
    assert selection["has_key"] is True   # no "no API key" warning for a provider


def test_an_explicit_choice_wins(provider):
    _choose("default")
    assert llm_selection.resolve_pipeline_llm_id() == "default"
    assert llm_selection.get_selection()["auto_selected"] is False


def test_not_ready_falls_back_with_the_providers_message(provider):
    provider.status = {"ready": False, "accepts_user": True, "models": [],
                       "message": "Run the provider's sign-in step."}
    assert llm_selection.resolve_pipeline_llm_id() == "default"
    selection = llm_selection.get_selection()
    assert selection["llm_id"] == "default"
    assert selection["provider_message"] == "Run the provider's sign-in step."


def test_a_provider_that_does_not_accept_the_user_is_silent(provider):
    provider.status = {"ready": True, "accepts_user": False, "models": []}
    assert llm_selection.resolve_pipeline_llm_id() == "default"
    assert llm_selection.get_selection()["provider_message"] == ""


def test_not_default_unless_the_operator_says_so(provider, plugins_config):
    plugins_config([provider_plugin(llm_provider={"default_when_ready": False})])
    llm_provider.clear_cache()
    assert llm_selection.resolve_pipeline_llm_id() == "default"


def test_choosing_a_provided_llm(provider):
    chosen = llm_selection.set_selection("plugin:example-plugin/other-model")
    assert chosen["llm_id"] == "plugin:example-plugin/other-model"
    assert chosen["auto_selected"] is False
    assert llm_selection.resolve_pipeline_llm_id() == "plugin:example-plugin/other-model"


@pytest.mark.parametrize("llm_id", [
    "plugin:example-plugin/unknown-model", "plugin:missing-plugin/example-model", "plugin:../x",
])
def test_only_offered_llms_can_be_chosen(provider, llm_id):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        llm_selection.set_selection(llm_id)
    assert e.value.status_code == 404


def test_a_chosen_provider_stays_chosen_while_not_ready(provider):
    llm_selection.set_selection("plugin:example-plugin/example-model")
    llm_provider.clear_cache()
    provider.status = {"ready": False, "accepts_user": True, "models": []}
    # The choice stays; generation explains why it can't run (below).
    assert llm_selection.resolve_pipeline_llm_id() == "plugin:example-plugin/example-model"
    assert llm_selection.get_selection()["chosen_was_deleted"] is False


def test_an_undeclared_provider_choice_counts_as_deleted(provider, plugins_config):
    _choose("plugin:gone-plugin/example-model")
    assert llm_selection.get_selection()["chosen_was_deleted"] is True


# ---- generation ---------------------------------------------------------------------

def _generate(system="SYSTEM", prompt=f"Survey: {PROMPT_MARKER}"):
    from llm import LLM
    agent = LLM(llm_selection.resolve_pipeline_llm_id(), system)
    return asyncio.run(agent.invoke(prompt))


def test_generation_goes_to_the_provider(provider, capsys):
    result = _generate()
    assert result.output == "<p>Written by the provider.</p>"
    call = next(c for c in provider.calls if c["event"] == "llm.generate")
    data = call["envelope"]["data"]
    assert data["model"] == "example-model" and data["system"] == "SYSTEM"
    assert PROMPT_MARKER in data["prompt"]
    assert data["max_output_chars"] == llm_provider.MAX_OUTPUT_CHARS
    assert call["timeout"] == 60 and call["max_bytes"] == llm_provider.GENERATE_MAX_BYTES
    # The provider path adds no logging of the prompt or the answer. (llm.LLM.invoke's
    # own "[LLM] Sending message" print predates this and applies to every LLM.)
    logged = [line for line in capsys.readouterr().out.splitlines() if "[PLUGINS]" in line]
    assert not any(PROMPT_MARKER in line or "Written by" in line for line in logged)


@pytest.mark.parametrize("answer, expected", [
    ({"error": {"code": "not_ready", "message": "Sign in again."}}, "Sign in again."),
    ({"error": {"code": "not_allowed"}}, llm_provider.NOT_ALLOWED),
    ({"error": {"code": "usage_limit", "message": "Resets at 18:00."}}, "Resets at 18:00."),
    ({"error": {"code": "failed", "message": "Traceback: /usr/lib/secret-path"}}, llm_provider.FAILED),
    ({"error": {"code": "timeout", "message": "stderr junk"}}, llm_provider.FAILED),
    ({"text": "   "}, llm_provider.FAILED),
    ({"text": "x" * (llm_provider.MAX_OUTPUT_CHARS + 1)}, llm_provider.FAILED),
    ({"something": "else"}, llm_provider.FAILED),
])
def test_generation_errors_are_mapped_and_never_retried(provider, answer, expected):
    provider.generate = answer
    with pytest.raises(llm_provider.ProviderUnavailable) as e:
        _generate()
    assert e.value.status_code == 409 and e.value.detail == expected
    assert provider.count("llm.generate") == 1


def test_a_transport_failure_is_generic(provider):
    assert llm_selection.resolve_pipeline_llm_id().startswith("plugin:")  # status cached as ready
    provider.fail = True
    with pytest.raises(llm_provider.ProviderUnavailable) as e:
        _generate()
    assert e.value.detail == llm_provider.FAILED


def test_not_ready_during_generation_drops_the_cached_status(provider):
    provider.generate = {"error": {"code": "not_ready"}}
    with pytest.raises(llm_provider.ProviderUnavailable):
        _generate()
    before = provider.count("llm.status")
    llm_selection.resolve_pipeline_llm_id()
    assert provider.count("llm.status") == before + 1


def test_drafting_shows_the_providers_reason(provider, monkeypatch):
    from domains.drafting import public as drafting
    from drafting_helpers import idea, seed_project
    import prompt
    import rag_run

    class Refusing:
        llm_selected = {"id": "x"}

        async def invoke(self, messages):
            raise llm_provider.ProviderUnavailable("Sign in again.")

    monkeypatch.setattr(rag_run, "content_agent_create", lambda *a, **k: Refusing())
    monkeypatch.setattr(prompt, "resolve_draft_template",
                        lambda platform: ({"id": "t", "name": "T", "template": "{Title}"}, False))
    seed_project("p1", [idea("i1", "Blog")])
    results = asyncio.run(drafting.draft_batch("p1", ["i1"]))
    assert results[0]["status"] == "failed" and results[0]["reason"] == "Sign in again."


# ---- the route ----------------------------------------------------------------------

def test_provided_llms_route_and_editor_dropdown(provider, user_id, jwt_keys):
    # Auth on these routes is enforced by test_route_auth.py; here, what they return.
    import main
    from fastapi.testclient import TestClient
    from jwt_utils import create_jwt_token
    http = TestClient(main.app)
    http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
    listing = http.get("/api/v2/llm-providers").json()
    assert listing["providers"][0]["plugin"] == "example-plugin"
    assert "signing" not in json.dumps(listing).lower()
    dropdown = http.get("/api/v2/llms?include_providers=true").json()["items"]
    ids = [row["id"] for row in dropdown]
    assert "default" in ids and "plugin:example-plugin/example-model" in ids
    provided = next(row for row in dropdown if row["id"].startswith("plugin:"))
    assert set(provided) == {"id", "name", "model", "provided_by"}
    assert all("sk-" not in str(row.get("APIkey") or "") for row in dropdown)


# ---- core stays generic ---------------------------------------------------------------

def test_core_names_no_provider():
    """Core must not know what sits behind a provider (CLAUDE.md §4.13)."""
    root = pathlib.Path(__file__).resolve().parents[2]
    banned = ("claude-code", "setup-token", "sk-ant-oat", "CLAUDE_CODE_")
    offenders = []
    for folder in ("BackEnd/src", "Web/src"):
        for path in (root / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            offenders += [f"{path.relative_to(root)}: {word}" for word in banned if word in text]
    assert offenders == []
