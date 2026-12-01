"""plugins.yaml loading and validation (CORE-01, CORE-12 compatibility)."""

import builtins

import pytest

import plugins
import user_management
from conftest import API_TOKEN, SIGNING_SECRET, example_plugin
from plugins import contract, registry
from user_models import RegisterUserRequest


def _only_error(state):
    assert len(state.errors) == 1, state.errors
    return state.errors[0]


# ---- flag off ---------------------------------------------------------------

def test_disabled_means_no_file_access_and_no_plugins(monkeypatch):
    monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED", raising=False)
    registry.reset()
    opened = []
    real_open = builtins.open
    monkeypatch.setattr(builtins, "open", lambda *a, **k: opened.append(a[0]) or real_open(*a, **k))

    assert registry.state().plugins == ()
    assert registry.get_subscribers("user.registration.requested", "sync") == []
    assert registry.registration_blocked() is False
    assert registry.resolve_token(API_TOKEN) is None
    assert not any("plugins" in str(path) for path in opened)


# ---- valid configs ----------------------------------------------------------

def test_empty_plugin_list_is_valid(plugins_config):
    state = plugins_config([])
    assert state.plugins == () and state.errors == ()
    assert registry.registration_blocked() is False


def test_valid_config_loads_and_logs_without_secrets(plugins_config, capsys):
    state = plugins_config([
        example_plugin(),
        example_plugin(
            name="other-plugin", url="https://other.example.com/hook",
            signing_secret_file="other.signing", api_token_file="example.token",
            owns_holds=["example_hold"],
            subscriptions=[
                {"event": "user.registration.requested", "mode": "sync", "on_failure": "allow"},
                {"event": "user.registered", "mode": "async"},
            ],
        ),
    ], secrets={"other.signing": "o" * 40})

    assert state.errors == ()
    assert [p.name for p in state.plugins] == ["example-plugin", "other-plugin"]
    sync = registry.get_subscribers("user.registration.requested", "sync")
    assert [s.plugin.name for s in sync] == ["example-plugin", "other-plugin"]
    assert sync[0].subscription.on_failure == "deny"        # the default
    assert sync[0].subscription.timeout_seconds == 2
    assert sync[1].subscription.timeout_seconds == registry.DEFAULT_TIMEOUT_SECONDS
    assert [s.plugin.name for s in registry.get_subscribers("user.registered", "async")] == ["other-plugin"]
    assert registry.plugin_owning_hold("example_hold").name == "other-plugin"
    assert registry.resolve_token(API_TOKEN).name == "other-plugin"
    assert registry.resolve_token("wrong") is None

    out = capsys.readouterr().out
    assert "[PLUGINS] example-plugin: user.registration.requested (sync, 2s, on_failure=deny)" in out
    assert "owns holds: example_hold" in out
    for secret in (SIGNING_SECRET, API_TOKEN, "o" * 40):
        assert secret not in out
    assert SIGNING_SECRET not in repr(state)


def test_sensitive_fields_on_a_sync_only_plugin(plugins_config, capsys):
    state = plugins_config([example_plugin(sensitive_fields=["password"])])
    assert state.errors == ()
    assert state.plugins[0].sensitive_fields == {"password"}
    assert "receives password" in capsys.readouterr().out


# ---- invalid configs: each logged, none fatal --------------------------------

@pytest.mark.parametrize("overrides, fragment", [
    ({"name": "Bad_Name"}, "name must match"),
    ({"url": "http://example.com/hook"}, "plain http"),
    ({"url": "http://aftercare-service:8000"}, "reserved internal service"),
    ({"contract": "^3.0"}, "does not accept"),
    ({"contract": "whenever"}, "not a valid range"),
    ({"contract": None}, "contract"),
    ({"signing_secret_file": "missing.signing"}, "missing or unreadable"),
    ({"signing_secret_file": "../outside"}, "outside AFTERCARE_PLUGINS_SECRETS_LOCATION"),
    ({"subscriptions": [{"event": "user.exploded", "mode": "sync"}]}, "unknown event"),
    ({"subscriptions": [{"event": "user.registered", "mode": "sync"}]}, "cannot be delivered sync"),
    ({"subscriptions": [{"event": "user.registration.requested", "mode": "async"}]}, "cannot be delivered async"),
    ({"subscriptions": [{"event": "user.registered", "mode": "async", "on_failure": "deny"}]}, "sync subscriptions only"),
    ({"subscriptions": [{"event": "user.registration.requested", "mode": "sync", "on_failure": "maybe"}]}, "on_failure must be"),
    ({"subscriptions": [{"event": "user.registration.requested", "mode": "sync", "timeout_seconds": 30}]}, "timeout_seconds"),
    ({"subscriptions": []}, "non-empty list"),
    ({"subscriptions": [{"event": "user.registration.requested", "mode": "sync"}] * 2}, "more than once"),
    ({"owns_holds": ["Bad Hold"]}, "invalid names"),
    ({"sensitive_fields": ["password"], "subscriptions": [
        {"event": "user.registration.requested", "mode": "sync"},
        {"event": "user.registered", "mode": "async"}]}, "no async subscriptions"),
    ({"sensitive_fields": ["ssn"]}, "not carried"),
    ({"subscription": []}, "unknown keys"),
])
def test_single_problem_is_reported(plugins_config, capsys, overrides, fragment):
    state = plugins_config([example_plugin(**overrides)])
    assert fragment in _only_error(state)
    assert state.plugins == ()
    assert registry.registration_blocked() is True
    assert "[ERROR] [PLUGINS]" in capsys.readouterr().out


def test_published_test_secret_is_refused(plugins_config):
    state = plugins_config([example_plugin()], secrets={"example.signing": contract.TEST_ONLY_SIGNING_SECRET})
    assert "test-only secret" in _only_error(state)


def test_short_secret_is_refused(plugins_config):
    state = plugins_config([example_plugin()], secrets={"example.signing": "short"})
    assert "shorter than" in _only_error(state)


def test_duplicate_names_and_shared_holds_and_tokens(plugins_config):
    state = plugins_config([
        example_plugin(owns_holds=["example_hold"], api_token_file="example.token"),
        example_plugin(owns_holds=["example_hold"], api_token_file="example.token"),
    ])
    joined = " | ".join(state.errors)
    assert "declared more than once" in joined
    assert "owned by more than one plugin" in joined
    assert "same api_token_file" in joined


@pytest.mark.parametrize("raw, fragment", [
    ("plugins: [unclosed", "not valid YAML"),
    ("just a string", "'plugins' list"),
    ("plugins: {}", "'plugins' list"),
])
def test_malformed_files(plugins_config, raw, fragment):
    assert fragment in _only_error(plugins_config(raw=raw))


def test_missing_file_blocks_registration(plugins_config):
    plugins_config([])
    (plugins_config.config_dir / "plugins.yaml").unlink()
    registry.reset()
    assert "not found" in _only_error(registry.load())


def test_every_problem_is_reported_not_just_the_first(plugins_config):
    state = plugins_config([example_plugin(name="BAD", contract="^9.0", url="ftp://x")])
    assert len(state.errors) == 3


# ---- fail closed ------------------------------------------------------------

def test_misconfigured_registry_blocks_registration_but_not_login(
        plugins_config, registered_user, monkeypatch):
    monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED")
    registered_user(username="existing", password="pw-long-enough")
    monkeypatch.setenv("AFTERCARE_PLUGINS_ENABLED", "true")

    plugins_config([example_plugin(contract="^9.0")])
    response = user_management.register_user(RegisterUserRequest(
        username="newcomer", email="new@example.com", password="pw-long-enough"))
    assert response.success is False
    assert response.message == user_management.REGISTRATION_UNAVAILABLE

    from user_models import LoginUserRequest
    assert user_management.login_user(LoginUserRequest(username="existing", password="pw-long-enough")).authenticated


def test_registry_loads_lazily_when_lifespan_did_not_run(plugins_config):
    plugins_config([example_plugin()])
    registry.reset()
    assert plugins.enabled()
    assert [p.name for p in registry.state().plugins] == ["example-plugin"]
