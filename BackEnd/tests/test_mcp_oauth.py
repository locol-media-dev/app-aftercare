"""CORE-43: OAuth 2.1 (authorization code + PKCE) for remote MCP clients."""

import base64
import hashlib
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import assistant_tokens
import main
import mcp_oauth

REDIRECT = "http://localhost:3000/callback"
ACCEPT = "application/json, text/event-stream"


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


@pytest.fixture
def oauth(monkeypatch, registered_user, jwt_keys):
    from jwt_utils import create_jwt_token
    monkeypatch.setenv("AFTERCARE_MCP_ENABLED", "true")
    monkeypatch.setenv("AFTERCARE_MCP_OAUTH_ENABLED", "true")
    monkeypatch.setenv("AFTERCARE_API_URL", "http://testserver")
    monkeypatch.setenv("AFTERCARE_WEB_URL", "http://web.test")
    main.limiter.reset()
    user_id = registered_user()
    with TestClient(main.app) as http:
        http.user_id = user_id
        http.session = {"Authorization": f"Bearer {create_jwt_token(user_id)}"}
        yield http
    main.limiter.reset()


def _register(http, redirect_uris=(REDIRECT,)):
    response = http.post("/oauth/register", json={"client_name": "Test Assistant",
                                                  "redirect_uris": list(redirect_uris)})
    assert response.status_code == 201, response.text
    return response.json()["client_id"]


def _authorize(http, client_id, challenge, redirect_uri=REDIRECT, **extra):
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
              "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz", **extra}
    return http.get("/oauth/authorize", params=params, follow_redirects=False)


def _consent(http, response, allow=True):
    request_id = parse_qs(urlsplit(response.headers["location"]).query)["authorize"][0]
    approved = http.post("/api/v2/oauth/approve", json={"request_id": request_id, "allow": allow},
                         headers=http.session)
    assert approved.status_code == 200, approved.text
    return parse_qs(urlsplit(approved.json()["redirect_url"]).query)


def _token(http, **form):
    return http.post("/oauth/token", data=form)


def _signed_in(http):
    """Register, authorize, consent and exchange: (client_id, token response)."""
    client_id = _register(http)
    verifier, challenge = _pkce()
    query = _consent(http, _authorize(http, client_id, challenge))
    tokens = _token(http, grant_type="authorization_code", code=query["code"][0], redirect_uri=REDIRECT,
                    client_id=client_id, code_verifier=verifier)
    assert tokens.status_code == 200, tokens.text
    return client_id, tokens.json()


def _mcp_status(http, token):
    return http.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                     headers={"Authorization": f"Bearer {token}", "Accept": ACCEPT}).status_code


# ---- the happy path ----------------------------------------------------------

def test_metadata_documents(oauth):
    server = oauth.get("/.well-known/oauth-authorization-server").json()
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert server["token_endpoint"] == "http://testserver/oauth/token"
    resource = oauth.get("/.well-known/oauth-protected-resource/api/mcp").json()
    assert resource["resource"].rstrip("/") == "http://testserver/api/mcp"
    unauthenticated = oauth.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                 headers={"Accept": ACCEPT})
    assert "resource_metadata=" in unauthenticated.headers["www-authenticate"]


def test_full_flow_ends_in_a_working_mcp_token(oauth):
    _, tokens = _signed_in(oauth)
    assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == mcp_oauth.ACCESS_TTL
    assert tokens["scope"] == "read write generate"
    assert _mcp_status(oauth, tokens["access_token"]) == 200
    listed = assistant_tokens.list_for(oauth.user_id)
    assert [(t["name"], t["source"]) for t in listed] == [("Test Assistant", "oauth")]


def test_state_and_issuer_come_back(oauth):
    client_id = _register(oauth)
    _, challenge = _pkce()
    query = _consent(oauth, _authorize(oauth, client_id, challenge))
    assert query["state"] == ["xyz"] and query["iss"] == ["http://testserver"]


def test_consent_details_for_web(oauth):
    client_id = _register(oauth)
    _, challenge = _pkce()
    response = _authorize(oauth, client_id, challenge, scope="read")
    request_id = parse_qs(urlsplit(response.headers["location"]).query)["authorize"][0]
    details = oauth.get(f"/api/v2/oauth/requests/{request_id}", headers=oauth.session).json()
    assert details == {**details, "client_name": "Test Assistant", "redirect_host": "localhost", "scopes": ["read"]}
    # Without a session, nothing.
    assert oauth.get(f"/api/v2/oauth/requests/{request_id}").status_code in (401, 403)


# ---- refusals ----------------------------------------------------------------

def test_deny_returns_access_denied_and_issues_nothing(oauth):
    client_id = _register(oauth)
    _, challenge = _pkce()
    query = _consent(oauth, _authorize(oauth, client_id, challenge), allow=False)
    assert query["error"] == ["access_denied"] and "code" not in query
    assert assistant_tokens.list_for(oauth.user_id) == []


def test_unregistered_redirect_never_redirects(oauth):
    client_id = _register(oauth)
    _, challenge = _pkce()
    response = _authorize(oauth, client_id, challenge, redirect_uri="https://evil.example/cb")
    assert response.status_code == 400 and "location" not in response.headers


def test_loopback_redirect_may_change_port(oauth):
    client_id = _register(oauth)
    _, challenge = _pkce()
    assert _authorize(oauth, client_id, challenge, redirect_uri="http://localhost:49152/callback").status_code == 302


def test_pkce_is_required(oauth):
    client_id = _register(oauth)
    response = oauth.get("/oauth/authorize", params={"response_type": "code", "client_id": client_id,
                                                     "redirect_uri": REDIRECT, "state": "s"},
                         follow_redirects=False)
    assert response.status_code == 302 and "error=invalid_request" in response.headers["location"]


def test_wrong_verifier_and_reused_code(oauth):
    client_id = _register(oauth)
    verifier, challenge = _pkce()
    code = _consent(oauth, _authorize(oauth, client_id, challenge))["code"][0]
    bad = _token(oauth, grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                 client_id=client_id, code_verifier=_pkce()[0])
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"
    # The code was spent by the failed attempt; the right verifier can't use it now.
    again = _token(oauth, grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                   client_id=client_id, code_verifier=verifier)
    assert again.json()["error"] == "invalid_grant"


def test_a_replayed_code_revokes_what_it_issued(oauth):
    client_id = _register(oauth)
    verifier, challenge = _pkce()
    code = _consent(oauth, _authorize(oauth, client_id, challenge))["code"][0]
    form = dict(grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                client_id=client_id, code_verifier=verifier)
    tokens = _token(oauth, **form).json()
    assert _token(oauth, **form).json()["error"] == "invalid_grant"
    assert _mcp_status(oauth, tokens["access_token"]) == 401


def test_expired_code(oauth, monkeypatch):
    client_id = _register(oauth)
    verifier, challenge = _pkce()
    code = _consent(oauth, _authorize(oauth, client_id, challenge))["code"][0]
    later = time.time() + mcp_oauth.CODE_TTL + 5
    monkeypatch.setattr(mcp_oauth.time, "time", lambda: later)
    response = _token(oauth, grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                      client_id=client_id, code_verifier=verifier)
    assert response.json()["error"] == "invalid_grant"


# ---- refresh -----------------------------------------------------------------

def test_refresh_rotates_and_reuse_revokes_the_connection(oauth):
    client_id, first = _signed_in(oauth)
    second = _token(oauth, grant_type="refresh_token", refresh_token=first["refresh_token"],
                    client_id=client_id).json()
    assert second["refresh_token"] != first["refresh_token"]
    assert _mcp_status(oauth, second["access_token"]) == 200
    assert _mcp_status(oauth, first["access_token"]) == 401  # replaced
    assert len(assistant_tokens.list_for(oauth.user_id)) == 1  # one row per connection

    reused = _token(oauth, grant_type="refresh_token", refresh_token=first["refresh_token"], client_id=client_id)
    assert reused.json()["error"] == "invalid_grant"
    assert _mcp_status(oauth, second["access_token"]) == 401


def test_revoking_on_the_connect_page_ends_the_connection(oauth):
    client_id, tokens = _signed_in(oauth)
    token_id = assistant_tokens.list_for(oauth.user_id)[0]["id"]
    assistant_tokens.revoke(oauth.user_id, token_id)
    assert _mcp_status(oauth, tokens["access_token"]) == 401
    refreshed = _token(oauth, grant_type="refresh_token", refresh_token=tokens["refresh_token"], client_id=client_id)
    assert refreshed.json()["error"] == "invalid_grant"


def test_revocation_endpoint(oauth):
    _, tokens = _signed_in(oauth)
    assert oauth.post("/oauth/revoke", data={"token": tokens["refresh_token"]}).status_code == 200
    assert _mcp_status(oauth, tokens["access_token"]) == 401
    assert oauth.post("/oauth/revoke", data={"token": "nonsense"}).status_code == 200


def test_a_held_account_cant_exchange(oauth, monkeypatch):
    client_id = _register(oauth)
    verifier, challenge = _pkce()
    code = _consent(oauth, _authorize(oauth, client_id, challenge))["code"][0]
    monkeypatch.setattr(mcp_oauth.plugins, "enabled", lambda: True)
    monkeypatch.setattr(mcp_oauth.holds, "has_holds", lambda user_id, conn=None: True)
    response = _token(oauth, grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                      client_id=client_id, code_verifier=verifier)
    assert response.json()["error"] == "invalid_grant"


# ---- client metadata documents -------------------------------------------------

def test_metadata_document_client(oauth, monkeypatch):
    url = "https://assistant.example/client.json"
    calls = []

    def fake_fetch(client_id):
        calls.append(client_id)
        return mcp_oauth._client_from_fields(client_id, "Example Assistant", ["https://assistant.example/cb"])

    monkeypatch.setattr(mcp_oauth, "metadata_fetcher", fake_fetch)
    _, challenge = _pkce()
    assert _authorize(oauth, url, challenge, redirect_uri="https://assistant.example/cb").status_code == 302
    assert _authorize(oauth, url, challenge, redirect_uri="https://assistant.example/cb").status_code == 302
    assert calls == [url]  # cached


@pytest.mark.parametrize("url,addresses", [
    ("http://assistant.example/c.json", ["93.184.216.34"]),
    ("https://assistant.example:8443/c.json", ["93.184.216.34"]),
    ("https://assistant.example/c.json", ["10.0.0.5"]),
    ("https://assistant.example/c.json", ["127.0.0.1"]),
    ("https://assistant.example/c.json", ["169.254.169.254"]),
    ("https://localhost/c.json", ["93.184.216.34"]),
])
def test_metadata_urls_must_be_public_https(url, addresses):
    with pytest.raises(mcp_oauth.OAuthProblem):
        mcp_oauth.check_metadata_url(url, resolver=lambda host: addresses)


def test_a_public_https_metadata_url_is_allowed():
    mcp_oauth.check_metadata_url("https://assistant.example/c.json", resolver=lambda host: ["93.184.216.34"])


def test_registration_rules(oauth):
    bad = oauth.post("/oauth/register", json={"client_name": "x", "redirect_uris": ["http://evil.example/cb"]})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_redirect_uri"
    secret = oauth.post("/oauth/register", json={"redirect_uris": [REDIRECT],
                                                 "token_endpoint_auth_method": "client_secret_basic"})
    assert secret.json()["error"] == "invalid_client_metadata"


# ---- off, and the public route list --------------------------------------------

def test_everything_404s_while_off(monkeypatch, registered_user, jwt_keys):
    monkeypatch.setenv("AFTERCARE_MCP_ENABLED", "true")
    monkeypatch.delenv("AFTERCARE_MCP_OAUTH_ENABLED", raising=False)
    with TestClient(main.app) as http:
        for path in ("/.well-known/oauth-authorization-server", "/oauth/authorize"):
            assert http.get(path).status_code == 404
        assert http.post("/oauth/token", data={}).status_code == 404


def test_public_oauth_routes_are_exactly_these():
    """These sit outside /api, so test_route_auth.py doesn't see them: list them here."""
    from fastapi.routing import APIRoute
    public = {r.path for r in main.app.routes if isinstance(r, APIRoute)
              and (r.path.startswith("/oauth") or r.path.startswith("/.well-known"))}
    assert public == set(mcp_oauth.PUBLIC_PATHS)
