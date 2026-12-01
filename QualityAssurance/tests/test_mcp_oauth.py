"""OAuth sign-in for remote MCP clients, end to end through the browser (CORE-43).

Plays the assistant over HTTP: register a client, start an authorization with PKCE,
follow the redirect into the web app, log in, Allow or Deny on the consent screen, then
exchange the code from the Return link for tokens and call /api/mcp with them.

Needs AFTERCARE_MCP_OAUTH_ENABLED (and MCP) on the deployment and AFTERCARE_WEB_URL pointing at
the web app; skips otherwise. The redirect URI is a loopback address nobody listens on:
the test reads the code from the Return link's href rather than following it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

import config
from mcp_client import McpClient, http, mcp_status, post_form, post_json
from pages import AssistantConsentPage, ConnectAssistantPage, HomePage

pytestmark = [pytest.mark.mcp, pytest.mark.oauth, pytest.mark.writes]

REDIRECT = "http://127.0.0.1:53682/callback"
CLIENT_NAME = "QA OAuth assistant"


@pytest.fixture(scope="module")
def oauth_enabled():
    status, _, body = http("GET", f"{config.API_URL}/.well-known/oauth-authorization-server", timeout=30)
    if status == 404:
        pytest.skip("OAuth sign-in is off on this deployment (AFTERCARE_MCP_OAUTH_ENABLED)")
    assert status == 200, body
    return json.loads(body)


@pytest.fixture
def client(oauth_enabled):
    """A freshly registered client, named uniquely so its Connect-page row is unambiguous."""
    name = f"{CLIENT_NAME} {secrets.token_hex(3)}"
    status, body = post_json(f"{config.API_URL}/oauth/register",
                             {"client_name": name, "redirect_uris": [REDIRECT]})
    assert status == 201, body
    return body["client_id"], name


@pytest.fixture
def client_id(client):
    return client[0]


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _start(client_id: str, challenge: str, **extra) -> str:
    """The consent URL /oauth/authorize redirects the browser to."""
    query = urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
                       "code_challenge": challenge, "code_challenge_method": "S256",
                       "state": "qa-state", **extra})
    status, headers, body = http("GET", f"{config.API_URL}/oauth/authorize?{query}", follow_redirects=False)
    assert status == 302, body
    location = headers.get("location") or headers.get("Location")
    assert "authorize=" in location
    return location


def _consent(page, consent_url: str) -> AssistantConsentPage:
    consent = AssistantConsentPage(page)
    login = consent.open_request(consent_url)
    assert consent.asking_notice().count() == 1
    login.login()
    consent.expect_shown()
    return consent


def test_metadata_points_at_this_server(oauth_enabled):
    assert oauth_enabled["issuer"] == config.API_URL
    assert oauth_enabled["code_challenge_methods_supported"] == ["S256"]
    status, headers, _ = http("POST", f"{config.API_URL}/api/mcp", data=b"{}", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}, timeout=30)
    assert status == 401
    assert "resource_metadata=" in (headers.get("www-authenticate") or headers.get("WWW-Authenticate") or "")


def test_allow_then_use_refresh_and_revoke(page, client):
    client_id, name = client
    verifier, challenge = _pkce()
    consent = _consent(page, _start(client_id, challenge, scope="read write"))
    assert consent.client_name() == name
    assert consent.returns_to() == "127.0.0.1"
    assert len(consent.scope_lines()) == 2  # read and write, not generate
    assert consent.signed_in_as() == config.USERNAME  # the one account it gets (CORE-45)

    consent.allow()
    returned = consent.returned_query()
    assert returned["state"] == "qa-state" and returned["iss"] == config.API_URL

    status, tokens = post_form(f"{config.API_URL}/oauth/token", {
        "grant_type": "authorization_code", "code": returned["code"], "redirect_uri": REDIRECT,
        "client_id": client_id, "code_verifier": verifier})
    assert status == 200, tokens
    assert tokens["scope"] == "read write"
    assistant = McpClient(tokens["access_token"])
    assert "get_overview" in assistant.tool_names() and "generate_drafts" not in assistant.tool_names()

    # The code works once.
    status, again = post_form(f"{config.API_URL}/oauth/token", {
        "grant_type": "authorization_code", "code": returned["code"], "redirect_uri": REDIRECT,
        "client_id": client_id, "code_verifier": verifier})
    assert again["error"] == "invalid_grant"
    assert mcp_status(tokens["access_token"]) == 401  # replaying the code revoked what it issued


def test_refresh_rotates_and_the_connect_page_revokes(page, client):
    client_id, name = client
    verifier, challenge = _pkce()
    consent = _consent(page, _start(client_id, challenge))
    consent.allow()
    code = consent.returned_query()["code"]
    _, first = post_form(f"{config.API_URL}/oauth/token", {
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
        "client_id": client_id, "code_verifier": verifier})
    _, second = post_form(f"{config.API_URL}/oauth/token", {
        "grant_type": "refresh_token", "refresh_token": first["refresh_token"], "client_id": client_id})
    assert mcp_status(second["access_token"]) == 200

    # The connection is listed as signed in, and revoking it there ends it.
    consent.main.click_key("authorize_done")
    connect = ConnectAssistantPage(page).open_from_sidebar()
    assert f"{name} (signed in)" in connect.token_names()
    assert connect.token_names().count(f"{name} (signed in)") == 1  # one row, despite the refresh
    connect.revoke(name)
    assert mcp_status(second["access_token"]) == 401
    _, refreshed = post_form(f"{config.API_URL}/oauth/token", {
        "grant_type": "refresh_token", "refresh_token": second["refresh_token"], "client_id": client_id})
    assert refreshed["error"] == "invalid_grant"


def test_deny_sends_access_denied_back(page, client_id):
    _, challenge = _pkce()
    consent = _consent(page, _start(client_id, challenge))
    consent.deny()
    returned = consent.returned_query()
    assert returned["error"] == "access_denied" and "code" not in returned


def test_a_used_request_cant_be_approved_twice(page, client_id):
    _, challenge = _pkce()
    consent_url = _start(client_id, challenge)
    consent = _consent(page, consent_url)
    consent.allow()
    # Opening the same link again starts a fresh session on an already-used request.
    login = consent.open_request(consent_url)
    login.login()
    HomePage(page).expect_loaded()
    assert consent.expired_warning().count() == 1


def test_an_unregistered_redirect_is_refused_without_redirecting(client_id):
    _, challenge = _pkce()
    query = urlencode({"response_type": "code", "client_id": client_id,
                       "redirect_uri": "https://evil.example/cb", "code_challenge": challenge,
                       "code_challenge_method": "S256"})
    status, headers, _ = http("GET", f"{config.API_URL}/oauth/authorize?{query}", follow_redirects=False)
    assert status == 400 and not (headers.get("location") or headers.get("Location"))
