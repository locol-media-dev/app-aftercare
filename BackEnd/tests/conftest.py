"""Shared fixtures for the BackEnd test suite.

Both services' auth modules are imported here: BackEnd/src is the code under test,
and Web/src supplies the minting half of the token round-trip, so the tests exercise
the real issuer rather than a reimplementation of it. pyproject.toml's
[tool.pytest.ini_options] pythonpath puts both on sys.path.
"""

import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa


@pytest.fixture(scope="session")
def jwt_keys(tmp_path_factory):
    """Write a throwaway RSA pair and EC pair, and point the loaders at them.

    Deliberately not scripts/generate-jwt-keys.sh: that writes into the repo's real
    keys/ directory, and --force there would log out every live session. Generating
    here also means the suite needs no OpenSSL and no prior setup step.
    """
    keys_dir = tmp_path_factory.mktemp("keys")

    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (keys_dir / "private_key.pem").write_bytes(signing_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    (keys_dir / "public_key.pem").write_bytes(signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ))

    enc_key = ec.generate_private_key(ec.SECP256R1())
    (keys_dir / "enc_private_key.pem").write_bytes(enc_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    (keys_dir / "enc_public_key.pem").write_bytes(enc_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ))

    previous = os.environ.get("AFTERCARE_JWT_KEYS_LOCATION")
    os.environ["AFTERCARE_JWT_KEYS_LOCATION"] = str(keys_dir)

    # Every loader is @lru_cache'd, so any that already ran - directly or via an
    # import side effect - is holding a key from the real keys/ directory or an
    # earlier tmp dir. Without this the env var above has no effect and the tests
    # would pass against the wrong keys, which is exactly the failure that would be
    # hardest to notice.
    _clear_key_caches()
    yield keys_dir

    if previous is None:
        os.environ.pop("AFTERCARE_JWT_KEYS_LOCATION", None)
    else:
        os.environ["AFTERCARE_JWT_KEYS_LOCATION"] = previous
    _clear_key_caches()


def _clear_key_caches():
    import jwt_auth
    import jwt_utils

    jwt_auth.load_public_key.cache_clear()
    jwt_auth.load_enc_private_key.cache_clear()
    jwt_utils.load_private_key.cache_clear()
    jwt_utils.load_enc_public_key.cache_clear()


@pytest.fixture(autouse=True)
def _no_user_context_between_tests():
    """Every test starts with no current user and no pin (CORE-45).

    Registration (init_user_database) sets the current user in the calling thread, and
    every test runs in the same thread, so without this a later test would start as
    whichever user an earlier one registered.
    """
    import db_manager
    db_manager._pinned_user_id.set(None)
    db_manager._current_user_id.set(None)
    yield
    db_manager._pinned_user_id.set(None)
    db_manager._current_user_id.set(None)


@pytest.fixture(autouse=True)
def _isolated_plugin_registry(monkeypatch):
    """Every test starts with plugins off and no registry loaded, and leaves none behind.

    The registry caches what it loaded in a module global, so without this one test's
    config (or its "plugins.yaml not found" error) would decide the next test's outcome.
    """
    from plugins import registry

    monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED", raising=False)
    registry.reset()
    yield
    registry.reset()


@pytest.fixture(autouse=True)
def _default_password_limits(monkeypatch):
    """Every test starts with the default password lengths (password_policy.limits()
    is cached per process, so a test that overrides them must not leak into the next)."""
    import password_policy

    monkeypatch.delenv("AFTERCARE_PASSWORD_MIN_LENGTH", raising=False)
    monkeypatch.delenv("AFTERCARE_PASSWORD_MAX_LENGTH", raising=False)
    password_policy.limits.cache_clear()
    yield
    password_policy.limits.cache_clear()


@pytest.fixture
def shared_db_path(tmp_path, monkeypatch):
    """Point the shared database and the per-user directory at a temp dir.

    Both paths are relative to BackEnd/ by default, i.e. the developer's real
    db/persistent_data.sqlite and db/users/. A test that registers a user without this
    fixture would write an account into that real database.
    """
    import db_manager
    import shared_db

    db_dir = tmp_path / "db"
    path = db_dir / "persistent_data.sqlite"
    monkeypatch.setattr(shared_db, "SHARED_DB_PATH", str(path))
    monkeypatch.setattr(db_manager, "USER_DB_DIR", str(db_dir / "users"))
    shared_db.init_shared_schema()
    return path


@pytest.fixture
def db_encryption_key(tmp_path, monkeypatch):
    """A throwaway Fernet key in place of keys/db_encryption.key.

    db_crypto._fernet() is lru_cached, so it is cleared on the way in (it may hold the
    real key, or an earlier test's) and on the way out (so this key does not leak into
    the next test).
    """
    from cryptography.fernet import Fernet

    import db_crypto

    key_dir = tmp_path / "db-key"
    key_dir.mkdir()
    (key_dir / "db_encryption.key").write_bytes(Fernet.generate_key())
    monkeypatch.setenv("AFTERCARE_DB_ENCRYPTION_KEY_LOCATION", str(key_dir))
    db_crypto._fernet.cache_clear()
    yield key_dir
    db_crypto._fernet.cache_clear()


@pytest.fixture
def bifrost_off(monkeypatch):
    """Registration calls provision_default_llm(). A developer shell with
    AFTERCARE_BIFROST_URL set must not turn a test into a network call."""
    import bifrost_manager

    monkeypatch.setattr(bifrost_manager, "BIFROST_ENABLED", False)


@pytest.fixture
def registered_user(shared_db_path, db_encryption_key, bifrost_off):
    """Register a user through the real code path. Returns a callable that does it."""
    import user_management
    from user_models import RegisterUserRequest

    def register(username="alice", password="correct horse", email=None):
        response = user_management.register_user(RegisterUserRequest(
            username=username, email=email or f"{username}@example.com", password=password,
        ))
        assert response.success, response
        return response.user_id

    return register


# A signing secret / token long enough to pass the registry's minimum length.
SIGNING_SECRET = "s" * 40
API_TOKEN = "t" * 40


@pytest.fixture
def fake_dns(monkeypatch):
    """Resolve every plugin host to a pod-network address, never touching real DNS.

    Returns the mapping, so a test can point one host somewhere else (or at an
    OSError to simulate "does not resolve").
    """
    from plugins import egress

    answers: dict = {}

    def resolve(host):
        answer = answers.get(host, ["10.0.0.5"])
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(egress, "_default_resolver", resolve)
    return answers


@pytest.fixture
def plugins_config(tmp_path, monkeypatch, fake_dns):
    """Factory: enable plugins, write plugins.yaml and secrets, and load the registry.

    Call it with a list of plugin entries (and optionally extra secret files, or raw
    YAML text). The namespace is set to aftercare so in-namespace http URLs are valid.
    Returns the loaded RegistryState. The registry is reset afterwards, so no state
    leaks into the next test.
    """
    import yaml

    from plugins import registry

    config_dir = tmp_path / "plugins-config"
    secrets_dir = tmp_path / "plugins-secrets"
    config_dir.mkdir()
    secrets_dir.mkdir()
    monkeypatch.setenv("AFTERCARE_PLUGINS_ENABLED", "true")
    monkeypatch.setenv("AFTERCARE_PLUGINS_CONFIG_LOCATION", str(config_dir))
    monkeypatch.setenv("AFTERCARE_PLUGINS_SECRETS_LOCATION", str(secrets_dir))
    monkeypatch.setenv("AFTERCARE_POD_NAMESPACE", "aftercare")
    monkeypatch.setenv("AFTERCARE_WEB_URL", "https://app.example.com")
    for var in ("AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS", "AFTERCARE_BIFROST_URL",
                "AFTERCARE_CLUSTER_DOMAIN", "AFTERCARE_SELF_SERVICE_NAME"):
        monkeypatch.delenv(var, raising=False)

    def write(entries=None, secrets=None, raw=None):
        default_secrets = {"example.signing": SIGNING_SECRET, "example.token": API_TOKEN}
        for name, value in {**default_secrets, **(secrets or {})}.items():
            (secrets_dir / name).write_text(value)
        text = raw if raw is not None else yaml.safe_dump({"plugins": entries or []})
        (config_dir / "plugins.yaml").write_text(text)
        registry.reset()
        return registry.load()

    write.config_dir = config_dir
    write.secrets_dir = secrets_dir
    yield write
    registry.reset()


def example_plugin(**overrides):
    """A valid plugins.yaml entry using the generic names core's docs use."""
    entry = {
        "name": "example-plugin",
        "url": "http://example-plugin:8080/hook",
        "contract": "^2.0",
        "signing_secret_file": "example.signing",
        "subscriptions": [
            {"event": "user.registration.requested", "mode": "sync", "timeout_seconds": 2},
        ],
    }
    entry.update(overrides)
    return entry


@pytest.fixture
def user_db(registered_user):
    """A freshly registered, fully seeded user, set as the current request's user.

    Seeding reads the real BackEnd/config/default YAML, so tests using this see what a
    new user would see. The current-user context is cleared on the way out.
    """
    import db_manager

    user_id = registered_user()
    db_manager.set_current_user(user_id)
    yield user_id
    db_manager.clear_current_user()


@pytest.fixture
def mcp(monkeypatch, registered_user, jwt_keys):
    """The real MCP catalogue over HTTP, as one user with every scope (mcp_helpers.py)."""
    import assistant_tokens
    import main
    from fastapi.testclient import TestClient
    from mcp_helpers import McpClient

    monkeypatch.setenv("AFTERCARE_MCP_ENABLED", "true")
    monkeypatch.setenv("AFTERCARE_API_URL", "http://testserver")
    main.limiter.reset()
    user_id = registered_user()
    token = assistant_tokens.create(user_id, "test", ["read", "write", "generate"], 30)["token"]
    with TestClient(main.app) as http:
        client = McpClient(http, user_id, token)
        client.registered_user = registered_user
        yield client
    main.limiter.reset()
