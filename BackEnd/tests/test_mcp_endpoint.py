"""CORE-35: the MCP endpoint at /api/mcp - auth, scopes, holds, limits, errors, tenancy.

Talks to the real app over HTTP (Starlette TestClient, with the lifespan run so the MCP
server is built), using a few test-only handlers registered for the duration of each
test. The real catalogue is checked in test_mcp_catalogue.py.
"""

import itertools

import pytest
from fastapi.testclient import TestClient
from limits import parse as parse_limit

import assistant_tokens
import db_manager
import main
from mcp_server import context, runtime
from mcp_server.context import user_tool

ACCEPT = "application/json, text/event-stream"
_ids = itertools.count(1)

TEST_LLM_SCOPE = "tests.fake_llm_route"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def test_handlers(monkeypatch):
    """Register throwaway handlers, and only those, for one test."""
    monkeypatch.setattr(context, "REGISTRY", {})
    monkeypatch.setattr(runtime, "HANDLER_MODULES", [])

    @user_tool(scope="read", description="Who am I?", read_only=True)
    def t_whoami() -> dict:
        return {"user": db_manager.get_current_user()}

    @user_tool(scope="write", description="Needs write.")
    def t_write() -> str:
        return "written"

    @user_tool(scope="read", description="Always fails.", read_only=True)
    def t_boom() -> str:
        raise RuntimeError("secret detail /srv/db/users/abc.sqlite")

    @user_tool(scope="generate", description="Pretends to call an LLM.",
               llm_limit=(TEST_LLM_SCOPE, "2/minute"))
    async def t_llm() -> str:
        return "drafted"

    @user_tool(scope="read", kind="prompt", description="A prompt.")
    def t_prompt() -> str:
        return "Start with get_overview."

    @user_tool(scope="generate", kind="prompt", description="A generate prompt.")
    def t_gen_prompt() -> str:
        return "Generate."

    return context.REGISTRY


@pytest.fixture
def mcp_env(monkeypatch, registered_user, jwt_keys, test_handlers):
    monkeypatch.setenv("AFTERCARE_MCP_ENABLED", "true")
    monkeypatch.setenv("AFTERCARE_API_URL", "http://testserver")
    with TestClient(main.app) as client:
        client.registered_user = registered_user
        yield client


def token_for(user_id, scopes=("read", "write", "generate")):
    return assistant_tokens.create(user_id, "test", list(scopes), 30)["token"]


def rpc(client, token, method, params=None, headers=None):
    request_headers = {"Accept": ACCEPT, "Content-Type": "application/json"}
    if token:
        request_headers["Authorization"] = f"Bearer {token}"
    request_headers.update(headers or {})
    body = {"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params or {}}
    return client.post("/api/mcp", json=body, headers=request_headers)


def call(client, token, tool, arguments=None):
    response = rpc(client, token, "tools/call", {"name": tool, "arguments": arguments or {}})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def text_of(result):
    return " ".join(block.get("text", "") for block in result["content"])


def payload(result):
    """A tool's return value, whether the SDK sent it as structured content or text."""
    import json
    structured = result.get("structuredContent")
    if structured is not None:
        if set(structured) == {"result"}:
            return structured["result"]
        return structured
    return json.loads(text_of(result))


# ---- auth ------------------------------------------------------------------

def test_no_token_is_401(mcp_env):
    response = rpc(mcp_env, None, "tools/list")
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")


@pytest.mark.parametrize("token", ["garbage", "aca_" + "x" * 43])
def test_bad_token_is_401(mcp_env, token):
    assert rpc(mcp_env, token, "tools/list").status_code == 401


def test_revoked_token_is_401(mcp_env):
    user_id = mcp_env.registered_user()
    created = assistant_tokens.create(user_id, "t", ["read"], 30)
    assert rpc(mcp_env, created["token"], "tools/list").status_code == 200
    assistant_tokens.revoke(user_id, created["id"])
    assert rpc(mcp_env, created["token"], "tools/list").status_code == 401


def test_token_in_query_string_is_refused(mcp_env):
    token = token_for(mcp_env.registered_user())
    response = mcp_env.post(f"/api/mcp?token={token}",
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                            headers={"Accept": ACCEPT})
    assert response.status_code == 401


def test_session_jwt_is_not_an_mcp_credential(mcp_env):
    from jwt_utils import create_jwt_token
    assert rpc(mcp_env, create_jwt_token(mcp_env.registered_user()), "tools/list").status_code == 401


def test_foreign_browser_origin_is_refused(mcp_env):
    token = token_for(mcp_env.registered_user())
    response = rpc(mcp_env, token, "tools/list", headers={"Origin": "https://evil.example"})
    assert response.status_code in (401, 403)


# ---- protocol --------------------------------------------------------------

def test_initialize_names_the_server_and_its_rules(mcp_env):
    token = token_for(mcp_env.registered_user())
    response = rpc(mcp_env, token, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    })
    result = response.json()["result"]
    assert result["serverInfo"]["name"] == "app-aftercare"
    assert "Nothing is ever posted" in result["instructions"]


def test_tools_run_as_the_tokens_user(mcp_env):
    alice = mcp_env.registered_user("alice")
    bob = mcp_env.registered_user("bob")
    alice_token, bob_token = token_for(alice), token_for(bob)
    for _ in range(2):  # interleaved
        assert payload(call(mcp_env, alice_token, "t_whoami")) == {"user": alice}
        assert payload(call(mcp_env, bob_token, "t_whoami")) == {"user": bob}


def test_user_context_is_reset_after_a_call():
    with db_manager.user_context("someone"):
        assert db_manager.get_current_user() == "someone"
    assert db_manager.get_current_user() is None


# ---- scopes ----------------------------------------------------------------

def test_lists_show_only_what_the_scopes_allow(mcp_env):
    token = token_for(mcp_env.registered_user(), scopes=["read"])
    tools = {t["name"] for t in rpc(mcp_env, token, "tools/list").json()["result"]["tools"]}
    assert tools == {"t_whoami", "t_boom"}
    prompts = {p["name"] for p in rpc(mcp_env, token, "prompts/list").json()["result"]["prompts"]}
    assert prompts == {"t_prompt"}


def test_a_hidden_tool_called_by_name_is_still_refused(mcp_env):
    token = token_for(mcp_env.registered_user(), scopes=["read"])
    result = call(mcp_env, token, "t_write")
    assert result["isError"] is True
    assert "doesn't have Edit access" in text_of(result)


# ---- holds -----------------------------------------------------------------

def test_held_account_is_refused(mcp_env, monkeypatch):
    token = token_for(mcp_env.registered_user())
    monkeypatch.setattr(context.plugins, "enabled", lambda: True)
    monkeypatch.setattr(context.holds, "has_holds", lambda user_id: True)
    result = call(mcp_env, token, "t_whoami")
    assert result["isError"] is True and "account_on_hold" in text_of(result)


# ---- limits ----------------------------------------------------------------

def test_llm_limit_is_shared_with_the_rest_route(mcp_env):
    user_id = mcp_env.registered_user()
    token = token_for(user_id)
    # Spend the budget the way the REST route's slowapi decorator would.
    for _ in range(2):
        main.limiter.limiter.hit(parse_limit("2/minute"), f"user:{user_id}", TEST_LLM_SCOPE)
    result = call(mcp_env, token, "t_llm")
    assert result["isError"] is True and "Too many AI requests" in text_of(result)


def test_llm_limit_counts_mcp_calls(mcp_env):
    token = token_for(mcp_env.registered_user())
    assert call(mcp_env, token, "t_llm")["isError"] is False
    assert call(mcp_env, token, "t_llm")["isError"] is False
    assert call(mcp_env, token, "t_llm")["isError"] is True


def test_per_token_limit(mcp_env, monkeypatch):
    monkeypatch.setenv("AFTERCARE_MCP_RATE_LIMIT", "2/minute")
    token = token_for(mcp_env.registered_user())
    assert call(mcp_env, token, "t_whoami")["isError"] is False
    assert call(mcp_env, token, "t_whoami")["isError"] is False
    result = call(mcp_env, token, "t_whoami")
    assert result["isError"] is True and "Too many requests" in text_of(result)


# ---- errors ----------------------------------------------------------------

def test_failures_are_generic(mcp_env):
    token = token_for(mcp_env.registered_user())
    result = call(mcp_env, token, "t_boom")
    text = text_of(result)
    assert result["isError"] is True
    assert "Something went wrong on the App Aftercare side" in text and "(ref " in text
    assert "secret" not in text and "sqlite" not in text and "RuntimeError" not in text


# ---- off -------------------------------------------------------------------

def test_off_means_404(monkeypatch, registered_user, jwt_keys, test_handlers):
    monkeypatch.delenv("AFTERCARE_MCP_ENABLED", raising=False)
    with TestClient(main.app) as client:
        token = token_for(registered_user())
        assert rpc(client, token, "tools/list").status_code == 404


def test_switched_off_at_runtime_means_404(mcp_env, monkeypatch):
    token = token_for(mcp_env.registered_user())
    monkeypatch.delenv("AFTERCARE_MCP_ENABLED")
    assert rpc(mcp_env, token, "tools/list").status_code == 404


def test_rest_routes_are_unaffected(mcp_env):
    assert mcp_env.get("/api/get-projects/").status_code in (401, 403)


# ---- guard -----------------------------------------------------------------

def test_every_handler_wears_user_tool(test_handlers):
    """The MCP form of test_route_auth.py: nothing in the catalogue skips the decorator."""
    for spec in context.REGISTRY.values():
        assert getattr(spec.fn, "__aftercare_user_tool__", False), spec.name
        assert spec.scope in context.SCOPES, spec.name
