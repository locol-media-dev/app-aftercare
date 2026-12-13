"""CORE-45: an assistant connection acts for exactly one user.

Four layers, tested separately:

1. the pin in db_manager - a pinned block can't become another user;
2. @user_tool - every call is pinned, a handler that tries to switch fails generically,
   and no handler may take a user-selecting parameter;
3. the real catalogue with two users - another user's ids look exactly like missing ones;
4. OAuth - a connection's rows all belong to one user, and a registered client belongs
   to the first user who approves it.
"""

import os
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import assistant_tokens
import db_manager
import main
import mcp_oauth
import shared_db
from mcp_helpers import McpClient
from mcp_server import context, runtime
from mcp_server.context import user_tool
from test_mcp_oauth import REDIRECT, _authorize, _pkce, _register, _token, oauth  # noqa: F401


# ---- 1. the pin --------------------------------------------------------------

def test_a_pinned_block_refuses_another_user():
    with db_manager.user_context("alice", pinned=True):
        with pytest.raises(db_manager.UserContextViolation):
            db_manager.set_current_user("bob")
        with pytest.raises(db_manager.UserContextViolation):
            with db_manager.user_context("bob"):
                pass
        with pytest.raises(db_manager.UserContextViolation):
            db_manager.clear_current_user()
        assert db_manager.get_current_user() == "alice"


def test_the_same_user_is_fine_inside_a_pin():
    with db_manager.user_context("alice", pinned=True):
        db_manager.set_current_user("alice")
        with db_manager.user_context("alice"):
            assert db_manager.get_current_user() == "alice"


def test_a_direct_contextvar_write_still_cant_open_another_file():
    with db_manager.user_context("alice", pinned=True):
        db_manager._current_user_id.set("bob")  # bypassing set_current_user
        with pytest.raises(db_manager.UserContextViolation):
            db_manager.get_current_user_db_path()


def test_the_pin_ends_with_the_block():
    with db_manager.user_context("alice", pinned=True):
        assert db_manager.get_pinned_user() == "alice"
    assert db_manager.get_pinned_user() is None
    assert db_manager.get_current_user() is None
    # Unpinned (REST-style) switching is unchanged.
    db_manager.set_current_user("bob")
    db_manager.set_current_user("carol")
    db_manager.clear_current_user()


def test_an_empty_user_is_refused():
    with pytest.raises(ValueError):
        with db_manager.user_context("", pinned=True):
            pass


# ---- 2. @user_tool -----------------------------------------------------------

@pytest.mark.parametrize("param", ["user_id", "username", "Email", "account", "on_behalf_of", "owner_id"])
def test_a_handler_with_a_user_parameter_cant_be_registered(monkeypatch, param):
    monkeypatch.setattr(context, "REGISTRY", {})
    namespace = {}
    exec(f"def handler({param}: str) -> str:\n    return ''", namespace)
    with pytest.raises(ValueError, match="CORE-45"):
        user_tool(scope="read", description="x")(namespace["handler"])
    assert context.REGISTRY == {}


def test_no_handler_in_the_catalogue_takes_a_user_parameter():
    import inspect
    runtime.load_handlers()
    assert context.REGISTRY, "the catalogue didn't load"
    for spec in context.REGISTRY.values():
        params = {p.lower() for p in inspect.signature(spec.fn).parameters}
        assert not params & context.FORBIDDEN_PARAMS, spec.name


def test_the_server_and_skill_say_one_account():
    from mcp_server.workflows import RULES
    assert "acts on the App Aftercare account this assistant was connected to" in runtime.INSTRUCTIONS
    assert "acts on the App Aftercare account this assistant was connected to" in RULES


@pytest.fixture
def switching(monkeypatch, registered_user, jwt_keys):
    """Two users and test-only handlers that try to reach the second one."""
    monkeypatch.setattr(context, "REGISTRY", {})
    monkeypatch.setattr(runtime, "HANDLER_MODULES", [])
    monkeypatch.setenv("AFTERCARE_MCP_ENABLED", "true")
    monkeypatch.setenv("AFTERCARE_API_URL", "http://testserver")
    alice = registered_user("alice")
    bob = registered_user("bob")

    @user_tool(scope="read", description="Tries to become bob.", read_only=True)
    def t_switch() -> str:
        db_manager.set_current_user(bob)
        db_manager.get_db_connection().close()
        return "reached bob"

    @user_tool(scope="read", description="Writes the ContextVar directly.", read_only=True)
    def t_sneak() -> str:
        db_manager._current_user_id.set(bob)
        db_manager.get_db_connection().close()
        return "reached bob"

    @user_tool(scope="read", description="Leaves bob as the current user.", read_only=True)
    async def t_leave() -> str:
        # Async handlers run on the loop, in the call's own context: a direct write here
        # survives until the after-call check.
        db_manager._current_user_id.set(bob)
        return "left bob behind"

    @user_tool(scope="read", description="Who am I?", read_only=True)
    def t_whoami() -> str:
        return db_manager.get_current_user()

    main.limiter.reset()
    with TestClient(main.app) as http:
        token = assistant_tokens.create(alice, "test", ["read"], 30)["token"]
        yield McpClient(http, alice, token), bob
    main.limiter.reset()


def _stat(user_id):
    path = db_manager.get_user_db_path(user_id)
    info = os.stat(path)
    return info.st_size, info.st_mtime_ns


@pytest.mark.parametrize("tool", ["t_switch", "t_sneak", "t_leave"])
def test_a_handler_that_reaches_for_another_user_fails_generically(switching, tool, caplog):
    client, bob = switching
    before = _stat(bob)
    error = client.call_error(tool)
    assert "Something went wrong on the App Aftercare side" in error and "(ref " in error
    assert "bob" not in error and bob not in error
    assert _stat(bob) == before
    assert any("user-binding violation" in r.getMessage() for r in caplog.records)
    # The next call is alice's again.
    assert client.call("t_whoami") == client.user_id


# ---- 3. the real catalogue, two users ----------------------------------------

@pytest.fixture
def two_users(mcp):
    """alice is the mcp fixture's user; bob has a project, an idea, a star and a voice."""
    bob_id = mcp.registered_user("bob")
    bob = McpClient(mcp.http, bob_id, assistant_tokens.create(bob_id, "bob", ["read", "write"], 30)["token"])
    channel = next(c for c in bob.call("list_channels")["items"] if c["enabled"])
    project = bob.call("create_project", question_set="Tell your story", name="Bob's secret bakery")
    pid = project["project_id"]
    idea = bob.call("add_post_idea", project_id=pid, title="Bob's intro", description="d",
                    content_type=(channel["content_types"] or ["story"])[0],
                    platform=channel["name"], goal="introduce")["idea"]
    bob.call("set_post_idea_star", project_id=pid, idea_id=idea["idea_id"], starred=True)
    voice = bob.call("save_voice", name="Bob's voice", prompt="Short and dry.")
    mcp.bob = bob
    mcp.bob_project = pid
    mcp.bob_idea = idea["idea_id"]
    mcp.bob_voice = voice["voice_id"]
    mcp.own_project = mcp.call("create_project", question_set="Tell your story", name="Alice's")["project_id"]
    return mcp


def _same_as_missing(client, tool, foreign: dict, missing: dict, **common):
    assert client.call_error(tool, **common, **foreign) == client.call_error(tool, **common, **missing)


def test_another_users_ids_look_like_missing_ones(two_users):
    a = two_users
    nobody = str(uuid.uuid4())
    for tool, extra in [("get_project", {}), ("get_project_survey_questions", {}),
                        ("list_post_ideas", {}), ("set_project_voice", {})]:
        _same_as_missing(a, tool, {"project_id": a.bob_project}, {"project_id": nobody}, **extra)
    idea_calls = [("update_post_idea", {"title": "Hijacked"}),
                  ("set_post_idea_star", {"starred": False}),
                  ("delete_post_idea", {"confirm": True}),
                  ("save_draft", {"text": "Hijacked"}),
                  ("get_draft", {})]
    for tool, extra in idea_calls:
        # Bob's project and idea from alice, and bob's idea in alice's own project.
        _same_as_missing(a, tool, {"project_id": a.bob_project, "idea_id": a.bob_idea},
                         {"project_id": nobody, "idea_id": nobody}, **extra)
        _same_as_missing(a, tool, {"project_id": a.own_project, "idea_id": a.bob_idea},
                         {"project_id": a.own_project, "idea_id": nobody}, **extra)
    _same_as_missing(a, "set_project_voice", {"voice_id": a.bob_voice}, {"voice_id": nobody},
                     project_id=a.own_project)
    _same_as_missing(a, "update_voice", {"voice_id": a.bob_voice}, {"voice_id": nobody}, name="Hijacked")


def test_bobs_data_is_untouched_and_unseen(two_users):
    a = two_users
    test_another_users_ids_look_like_missing_ones(a)
    ideas = a.bob.call("list_post_ideas", project_id=a.bob_project)["items"]
    assert [(i["title"], i["starred"]) for i in ideas] == [("Bob's intro", True)]
    assert "Bob's voice" in [v["name"] for v in a.bob.call("list_voices")["items"]]
    seen = repr(a.call("get_overview")) + repr(a.call("list_projects")) + repr(a.call("list_voices"))
    for secret in (a.bob_project, a.bob_idea, a.bob_voice, "Bob's secret bakery", "Bob's voice"):
        assert secret not in seen


def test_credentials_dont_cross(mcp):
    from jwt_utils import create_jwt_token
    jwt = create_jwt_token(mcp.user_id)
    mcp_with_jwt = mcp.http.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                 headers={"Authorization": f"Bearer {jwt}",
                                          "Accept": "application/json, text/event-stream"})
    assert mcp_with_jwt.status_code == 401
    rest_with_token = mcp.http.get("/api/v2/projects", headers={"Authorization": f"Bearer {mcp.token}"})
    assert rest_with_token.status_code in (401, 403)


# ---- 4. OAuth ----------------------------------------------------------------

def _request_id(response):
    return parse_qs(urlsplit(response.headers["location"]).query)["authorize"][0]


def _session(user_id):
    from jwt_utils import create_jwt_token
    return {"Authorization": f"Bearer {create_jwt_token(user_id)}"}


def _approve(http, request_id, headers, allow=True):
    return http.post("/api/v2/oauth/approve", json={"request_id": request_id, "allow": allow}, headers=headers)


def _connect(http, client_id, headers, redirect_uri=REDIRECT):
    """Authorize + consent as `headers`' user + exchange: the token response."""
    verifier, challenge = _pkce()
    approved = _approve(http, _request_id(_authorize(http, client_id, challenge, redirect_uri=redirect_uri)), headers)
    assert approved.status_code == 200, approved.text
    code = parse_qs(urlsplit(approved.json()["redirect_url"]).query)["code"][0]
    tokens = _token(http, grant_type="authorization_code", code=code, redirect_uri=redirect_uri,
                    client_id=client_id, code_verifier=verifier)
    assert tokens.status_code == 200, tokens.text
    return tokens.json()


@pytest.fixture
def two_accounts(oauth, registered_user):
    oauth.bob_id = registered_user("bob")
    oauth.bob_session = _session(oauth.bob_id)
    return oauth


def _owner(client_id):
    with shared_db.connection() as conn:
        return conn.execute("SELECT owner_user_id FROM oauth_clients WHERE client_id = ?",
                            (client_id,)).fetchone()[0]


def test_a_registered_client_belongs_to_its_first_approver(two_accounts):
    http = two_accounts
    client_id = _register(http)
    _connect(http, client_id, http.session)
    assert _owner(client_id) == http.user_id

    _, challenge = _pkce()
    request_id = _request_id(_authorize(http, client_id, challenge))
    described = http.get(f"/api/v2/oauth/requests/{request_id}", headers=http.bob_session)
    assert described.status_code == 403 and described.json()["detail"] == mcp_oauth.OTHER_ACCOUNT
    for allow in (True, False):
        refused = _approve(http, request_id, http.bob_session, allow=allow)
        assert refused.status_code == 403 and refused.json()["detail"] == mcp_oauth.OTHER_ACCOUNT
    # Not consumed: alice can still use it.
    assert http.get(f"/api/v2/oauth/requests/{request_id}", headers=http.session).status_code == 200
    assert _approve(http, request_id, http.session).status_code == 200
    assert _owner(client_id) == http.user_id


def test_denying_an_unowned_client_doesnt_claim_it(two_accounts):
    http = two_accounts
    client_id = _register(http)
    _, challenge = _pkce()
    assert _approve(http, _request_id(_authorize(http, client_id, challenge)), http.bob_session,
                    allow=False).status_code == 200
    assert _owner(client_id) is None
    _connect(http, client_id, http.session)
    assert _owner(client_id) == http.user_id


def test_a_shared_metadata_client_gives_each_user_their_own_connection(two_accounts, monkeypatch):
    http = two_accounts
    url = "https://assistant.example/client.json"
    redirect = "https://assistant.example/cb"
    monkeypatch.setattr(mcp_oauth, "metadata_fetcher",
                        lambda cid: mcp_oauth._client_from_fields(cid, "Shared Assistant", [redirect]))
    alice = _connect(http, url, http.session, redirect_uri=redirect)
    bob = _connect(http, url, http.bob_session, redirect_uri=redirect)
    assert _owner(url) is None
    assert assistant_tokens.resolve(alice["access_token"]).user_id == http.user_id
    assert assistant_tokens.resolve(bob["access_token"]).user_id == http.bob_id

    refreshed = _token(http, grant_type="refresh_token", refresh_token=alice["refresh_token"], client_id=url)
    assert refreshed.status_code == 200, refreshed.text
    assert assistant_tokens.resolve(refreshed.json()["access_token"]).user_id == http.user_id

    http.post("/oauth/revoke", data={"token": refreshed.json()["refresh_token"]})
    assert assistant_tokens.resolve(refreshed.json()["access_token"]) is None
    assert assistant_tokens.resolve(bob["access_token"]).user_id == http.bob_id


def _family_id(user_id, client_id):
    with shared_db.connection() as conn:
        return conn.execute("SELECT parent_id FROM assistant_tokens WHERE user_id = ? AND client_id = ? "
                            "AND kind = 'refresh' AND revoked_at IS NULL", (user_id, client_id)).fetchone()[0]


def test_a_family_holding_another_users_row_is_revoked(two_accounts):
    http = two_accounts
    client_id = _register(http)
    tokens = _connect(http, client_id, http.session)
    family = _family_id(http.user_id, client_id)
    with shared_db.connection() as conn:
        assistant_tokens.insert(conn, user_id=http.bob_id, name="planted", scopes=["read"], ttl_seconds=3600,
                                kind="access", source="oauth", client_id=client_id, parent_id=family)
    refreshed = _token(http, grant_type="refresh_token", refresh_token=tokens["refresh_token"], client_id=client_id)
    assert refreshed.status_code == 400 and refreshed.json()["error"] == "invalid_grant"
    assert assistant_tokens.resolve(tokens["access_token"]) is None
    with shared_db.connection() as conn:
        live = conn.execute("SELECT COUNT(*) FROM assistant_tokens WHERE parent_id = ? AND revoked_at IS NULL",
                            (family,)).fetchone()[0]
    assert live == 0


def test_issue_itself_refuses_a_mixed_family(two_accounts):
    http = two_accounts
    family = str(uuid.uuid4())
    with shared_db.connection() as conn:
        assistant_tokens.insert(conn, user_id=http.bob_id, name="b", scopes=["read"], ttl_seconds=60,
                                kind="access", source="oauth", client_id="c", parent_id=family)
    with pytest.raises(RuntimeError):
        with shared_db.connection() as conn:
            mcp_oauth._issue(conn, http.user_id, {"client_id": "c", "name": "c"}, ["read"], family)


def test_a_code_for_another_owners_client_is_refused(two_accounts):
    http = two_accounts
    client_id = _register(http)
    verifier, challenge = _pkce()
    approved = _approve(http, _request_id(_authorize(http, client_id, challenge)), http.session)
    code = parse_qs(urlsplit(approved.json()["redirect_url"]).query)["code"][0]
    with shared_db.connection() as conn:  # as if bob had owned it all along
        conn.execute("UPDATE oauth_clients SET owner_user_id = ? WHERE client_id = ?", (http.bob_id, client_id))
    refused = _token(http, grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                     client_id=client_id, code_verifier=verifier)
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_grant"


def test_a_connection_from_before_core45_claims_its_client_on_refresh(two_accounts):
    http = two_accounts
    client_id = _register(http)
    tokens = _connect(http, client_id, http.session)
    with shared_db.connection() as conn:
        conn.execute("UPDATE oauth_clients SET owner_user_id = NULL WHERE client_id = ?", (client_id,))
    refreshed = _token(http, grant_type="refresh_token", refresh_token=tokens["refresh_token"], client_id=client_id)
    assert refreshed.status_code == 200, refreshed.text
    assert _owner(client_id) == http.user_id
