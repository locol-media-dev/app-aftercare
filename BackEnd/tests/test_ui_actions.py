"""Plugin UI actions (CORE-20) and ui.action.submitted (CORE-21): declaring, drawing, submitting."""

import copy
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main
import shared_db
from conftest import example_plugin
from db_crypto import decrypt_value
from plugins import outbox, registry, ui_actions
from plugins.contract_spec import EXAMPLE_UI_ACTIONS, UiActions
from plugins.events import UiActionSubmitted, UserRegistered

UI_SUB = {"event": "ui.action.submitted", "mode": "async"}


def action(**overrides):
    entry = copy.deepcopy(EXAMPLE_UI_ACTIONS["ui_actions"][0])
    entry.update(overrides)
    return entry


def declaring_plugin(actions=None, **overrides):
    return example_plugin(name="example-plugin", subscriptions=[UI_SUB],
                          ui_actions=[action()] if actions is None else actions, **overrides)


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def env(registered_user, plugins_config, jwt_keys):
    """A declaring plugin, plus a second plugin that also subscribes (and must get nothing)."""
    plugins_config([
        declaring_plugin(),
        example_plugin(name="other-plugin", signing_secret_file="other.signing", subscriptions=[UI_SUB]),
    ], secrets={"other.signing": "o" * 40})
    user_id = registered_user()
    from jwt_utils import create_jwt_token
    return SimpleNamespace(user_id=user_id, headers={"Authorization": f"Bearer {create_jwt_token(user_id)}"})


def submit(env, values=None, screen="business-survey-page-3", path="example-plugin/example_action"):
    body = {"screen": screen, "values": {"kind": "a", "body": "Ten or more characters."} if values is None else values}
    return TestClient(main.app).post(f"/api/v2/plugin-ui/actions/{path}", json=body, headers=env.headers)


def outbox_rows(db):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT plugin, event, envelope FROM plugin_outbox ORDER BY id").fetchall()


# ---- declaring ------------------------------------------------------------------

def test_valid_declaration_loads_and_is_logged(plugins_config, capsys):
    state = plugins_config([declaring_plugin()])
    assert state.errors == () and state.ui_action_errors == ()
    [loaded] = registry.get_ui_actions()
    assert (loaded.plugin, loaded.id, loaded.label) == ("example-plugin", "example_action", "📝 Example")
    assert [f.type for f in loaded.fields] == ["choice", "text"]
    assert "[PLUGINS] example-plugin: ui action example_action ('📝 Example')" in capsys.readouterr().out


@pytest.mark.parametrize("bad, fragment", [
    (action(id="Bad-Id"), "id must match"),
    (action(label="x" * 25), "label is longer than 24"),
    (action(title=""), "title is required"),
    (action(confirmation="Thanks {name}"), "only the {email} placeholder"),
    (action(fields=[]), "fields must list 1 to 5"),
    (action(fields=[{"name": "a", "type": "file", "label": "A"}]), "type must be 'choice' or 'text'"),
    (action(fields=[{"name": "a", "type": "choice", "label": "A", "options": [{"value": "x", "label": "X"}]}]),
     "needs 2 to 6 options"),
    (action(fields=[{"name": "a", "type": "text", "label": "A", "max_length": 5000}]), "max_length must be"),
    (action(fields=[{"name": "a", "type": "text", "label": "A"}, {"name": "a", "type": "text", "label": "B"}]),
     "field names must be unique"),
    (action(note="two\nlines"), "one line of plain text"),
    (action(colour="red"), "unknown keys"),
])
def test_a_bad_action_is_dropped_without_blocking_registration(plugins_config, capsys, bad, fragment):
    state = plugins_config([declaring_plugin([bad, action(id="good_one")])])
    assert state.errors == ()
    assert registry.registration_blocked() is False
    assert [a.id for a in registry.get_ui_actions()] == ["good_one"]
    assert any(fragment in e for e in state.ui_action_errors), state.ui_action_errors
    out = capsys.readouterr().out
    assert "[ERROR] [PLUGINS]" in out and "that action is not shown" in out


def test_actions_need_the_subscription(plugins_config):
    state = plugins_config([example_plugin(ui_actions=[action()])])   # subscribes only to the sync hook
    assert state.errors == () and registry.get_ui_actions() == []
    assert "need an async subscription to ui.action.submitted" in state.ui_action_errors[0]


def test_duplicate_ids_keep_the_first(plugins_config):
    state = plugins_config([declaring_plugin([action(), action(label="Second")])])
    assert [a.label for a in registry.get_ui_actions()] == ["📝 Example"]
    assert "used twice" in state.ui_action_errors[0]


def test_no_actions_when_plugins_are_disabled():
    assert registry.get_ui_actions() == []


def test_published_example_passes_the_parser_and_the_schema():
    errors = []
    subscriptions = (registry.Subscription("ui.action.submitted", "async", 3.0, None),)
    assert len(ui_actions.parse(EXAMPLE_UI_ACTIONS["ui_actions"], "example-plugin", subscriptions, errors)) == 1
    assert errors == []
    UiActions.model_validate(EXAMPLE_UI_ACTIONS)


# ---- drawing --------------------------------------------------------------------

def test_get_actions_returns_what_web_draws(env):
    response = TestClient(main.app).get("/api/v2/plugin-ui/actions", headers=env.headers)
    assert response.status_code == 200
    [drawn] = response.json()["actions"]
    assert drawn["plugin"] == "example-plugin" and drawn["title"] == "Tell us something"
    assert drawn["fields"][0]["options"] == [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]
    assert drawn["fields"][1] == {"name": "body", "type": "text", "label": "Message", "required": True,
                                  "default": None, "options": [], "min_length": 10, "max_length": 2000,
                                  "multiline": True}
    assert "confirmation" not in drawn          # filled in server-side, with the email


def test_get_actions_is_empty_without_plugins(registered_user, jwt_keys):
    from jwt_utils import create_jwt_token
    headers = {"Authorization": f"Bearer {create_jwt_token(registered_user())}"}
    assert TestClient(main.app).get("/api/v2/plugin-ui/actions", headers=headers).json() == {"actions": []}


def test_routes_need_a_token(env):
    client = TestClient(main.app)
    assert client.get("/api/v2/plugin-ui/actions").status_code in (401, 403)
    assert client.post("/api/v2/plugin-ui/actions/example-plugin/example_action", json={}).status_code in (401, 403)


# ---- submitting -----------------------------------------------------------------

def test_submission_goes_to_the_declaring_plugin_only(env, shared_db_path):
    response = submit(env)
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["message"] == "Thanks — a copy is on its way to alice@example.com."

    [(plugin, event, stored)] = outbox_rows(shared_db_path)
    assert (plugin, event) == ("example-plugin", "ui.action.submitted")
    assert "Ten or more" not in stored                       # encrypted at rest
    envelope = json.loads(decrypt_value(stored))
    assert envelope["data"] == {
        "submission_id": body["submission_id"], "action": "example_action", "user_id": env.user_id,
        "username": "alice", "email": "alice@example.com", "screen": "business-survey-page-3",
        "values": {"kind": "a", "body": "Ten or more characters."},
    }


def test_values_are_trimmed_and_a_bad_screen_becomes_null(env, shared_db_path):
    assert submit(env, values={"kind": "b", "body": "   padded message   "}, screen="<script>").status_code == 200
    data = json.loads(decrypt_value(outbox_rows(shared_db_path)[0][2]))["data"]
    assert data["screen"] is None and data["values"] == {"kind": "b", "body": "padded message"}


def test_an_omitted_choice_takes_its_default(env, shared_db_path):
    assert submit(env, values={"body": "Ten or more characters."}).status_code == 200
    assert json.loads(decrypt_value(outbox_rows(shared_db_path)[0][2]))["data"]["values"]["kind"] == "a"


@pytest.mark.parametrize("values, problem", [
    ({"kind": "a", "body": "short"}, "Message needs at least 10 characters."),
    ({"kind": "a"}, "Message is required."),
    ({"kind": "a", "body": "   "}, "Message is required."),
    ({"kind": "z", "body": "Ten or more characters."}, "Type: choose one of the options."),
    ({"kind": "a", "body": "x" * 2001}, "Message can be at most 2000 characters."),
    ({"kind": "a", "body": "Ten or more characters.", "extra": "x"}, "Unexpected fields: extra."),
    ({"kind": "a", "body": 12345678901}, "Message must be text."),
])
def test_values_that_do_not_fit_are_422_with_readable_problems(env, shared_db_path, values, problem):
    response = submit(env, values=values)
    assert response.status_code == 422
    assert problem in response.json()["detail"]["problems"]
    assert outbox_rows(shared_db_path) == []


@pytest.mark.parametrize("path", ["example-plugin/nope", "other-plugin/example_action", "missing/example_action"])
def test_unknown_actions_are_404(env, path):
    assert submit(env, path=path).status_code == 404


def test_rate_limit_is_per_user_per_action(env):
    for _ in range(10):
        assert submit(env).status_code == 200
    limited = submit(env)
    assert limited.status_code == 429
    assert "several of these recently" in limited.text


def test_logs_carry_no_values(env, capsys):
    submit(env)
    out = capsys.readouterr().out
    assert "Ten or more" not in out and "alice@example.com" not in out
    assert "ui action example-plugin/example_action submitted" in out


# ---- declarer-only delivery -----------------------------------------------------

def _payload():
    return UiActionSubmitted(submission_id="s", action="example_action", user_id="u", username="alice",
                             email="alice@example.com", values={"body": "x"})


def test_declarer_only_events_need_a_recipient(env):
    with shared_db.connection() as conn:
        with pytest.raises(ValueError, match="recipient"):
            outbox.enqueue("ui.action.submitted", _payload(), conn)


def test_recipient_is_refused_for_ordinary_events(env):
    with shared_db.connection() as conn:
        with pytest.raises(ValueError, match="declarer-only"):
            outbox.enqueue("user.registered", UserRegistered(user_id="u", username="a", email="a@x.y"),
                           conn, recipient="example-plugin")


def test_a_recipient_that_does_not_subscribe_gets_nothing(env, shared_db_path):
    with shared_db.connection() as conn:
        assert outbox.enqueue("ui.action.submitted", _payload(), conn, recipient="not-a-plugin") == 0
    assert outbox_rows(shared_db_path) == []


def test_ui_action_submitted_cannot_be_sync(plugins_config):
    state = plugins_config([example_plugin(subscriptions=[{"event": "ui.action.submitted", "mode": "sync"}])])
    assert any("cannot be delivered sync" in e for e in state.errors)
