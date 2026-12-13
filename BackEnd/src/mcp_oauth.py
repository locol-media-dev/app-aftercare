"""OAuth 2.1 sign-in for remote MCP clients (CORE-43).

Some assistants - claude.ai custom connectors, for one - can't be given a token; they
connect to a remote MCP server only through OAuth. This is the smallest authorization
server that serves them: authorization code with PKCE (S256), public clients only,
refresh tokens rotated on every use. The access tokens it issues are ordinary assistant
tokens (assistant_tokens.py, source='oauth'), so /api/mcp checks them exactly as it
checks a pasted one, and the user sees and revokes them on Connect an AI assistant.

Who does what:

    client ── GET /oauth/authorize ──▶ BackEnd: validate, store the request, 302 to Web
    Web    ── ?authorize=<request_id>: log in if needed, show the consent screen
    Web    ── POST /api/v2/oauth/approve (the user's session JWT) ──▶ BackEnd: issue a code
    browser ◀── Web shows "Return to <client>" (the redirect URL with code and state)
    client ── POST /oauth/token (code + verifier) ──▶ BackEnd: access + refresh token

The approve call carries the session token only Web can mint, so BackEnd learns *which
user* approved from the same proof every other route relies on; it never sees the
password, and Web never sees the code verifier.

Clients are identified either by a Client ID Metadata Document - client_id is an https
URL whose JSON lists its name and redirect URIs - or by Dynamic Client Registration
(/oauth/register). Fetching a metadata document is outbound traffic to a URL a stranger
chose, so it is held to stricter rules than plugin deliveries (plugins/egress.py):
https on 443 only, every resolved address public, the internal names egress refuses
refused here too, no redirects, no proxies, 5 seconds, 64 KB. A name could still resolve
differently between the check and the fetch (DNS rebinding); that residual risk is
recorded in docs/security-management.md §11.

One connection, one user (CORE-45). An OAuth connection is a token family: one code,
then access and refresh tokens sharing a parent_id. Every row in it belongs to the user
who approved it, and a family found holding another user's row is revoked. A client
registered through /oauth/register (one per assistant install) also belongs to the first
user who approves it; anyone else is told it was set up for a different account. A
metadata-document client (claude.ai, say) is one URL shared by every user, so it has no
owner - each user who approves it gets a separate connection of their own.

Public routes (no token can exist yet): the metadata documents, /oauth/authorize,
/oauth/token, /oauth/register and /oauth/revoke. They are outside /api, so the route
inventory test doesn't see them; tests/test_mcp_oauth.py lists them instead. Each is
rate-limited per IP. Everything 404s unless AFTERCARE_MCP_OAUTH_ENABLED (and MCP) is on.
"""

import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import time
import uuid
from typing import Callable, Dict, List, Optional
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

import assistant_tokens
import holds
import mcp_flags
import plugins
import shared_db
from plugins import egress

REQUEST_TTL = 600
CODE_TTL = 60
ACCESS_TTL = 3600
REFRESH_TTL = 90 * 24 * 3600
CLIENT_CACHE_TTL = 24 * 3600
FETCH_TIMEOUT = 5
MAX_METADATA_BYTES = 64 * 1024
MAX_REDIRECT_URIS = 10
MAX_CLIENT_NAME = 100
_VERIFIER = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1", "[::1]")


OTHER_ACCOUNT = ("This assistant was set up for a different App Aftercare account. "
                 "Connect it again from your assistant.")


class OAuthProblem(Exception):
    def __init__(self, error: str, description: str):
        super().__init__(description)
        self.error, self.description = error, description


# ---- addresses -----------------------------------------------------------------

def api_url() -> str:
    from mcp_server.runtime import public_api_url
    return public_api_url()


def resource_url() -> str:
    return api_url() + "/api/mcp"


def web_url() -> str:
    return (os.environ.get("AFTERCARE_WEB_URL") or "").strip().rstrip("/")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _enabled_or_404() -> None:
    if not mcp_flags.oauth_enabled():
        raise HTTPException(status_code=404, detail="Not Found")


# ---- clients -------------------------------------------------------------------

def valid_redirect_uri(uri: str) -> bool:
    """https anywhere, or http to this machine (native apps, RFC 8252). No fragments."""
    try:
        parts = urlsplit(uri)
    except ValueError:
        return False
    if parts.fragment or not parts.hostname:
        return False
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS


def redirect_matches(registered: List[str], presented: str) -> bool:
    """Exact match, except that a loopback redirect may use any port (RFC 8252 §7.3)."""
    if presented in registered:
        return True
    try:
        p = urlsplit(presented)
    except ValueError:
        return False
    if p.scheme != "http" or p.hostname not in LOOPBACK_HOSTS:
        return False
    for uri in registered:
        r = urlsplit(uri)
        if (r.scheme, r.hostname, r.path, r.query) == (p.scheme, p.hostname, p.path, p.query):
            return True
    return False


def _resolve(host: str) -> List[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


def check_metadata_url(url: str, resolver: Callable[[str], List[str]] = None) -> None:
    """Raise OAuthProblem unless `url` is a public https URL core may fetch."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise OAuthProblem("invalid_client", "client_id is not a valid URL.") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or port not in (None, 443) or parts.username or parts.password:
        raise OAuthProblem("invalid_client", "client_id must be a plain https URL.")
    settings = egress.EgressSettings.from_env()
    if host in egress._denied_names(settings) or host == "localhost" or host.endswith(".localhost"):
        raise OAuthProblem("invalid_client", "client_id points at an internal host.")
    try:
        addresses = (resolver or _resolve)(host)
    except OSError:
        raise OAuthProblem("invalid_client", "client_id's host doesn't resolve.") from None
    if not addresses or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise OAuthProblem("invalid_client", "client_id points at a non-public address.")


def fetch_client_metadata(client_id: str) -> dict:
    """Fetch and validate a Client ID Metadata Document. Raises OAuthProblem."""
    check_metadata_url(client_id)
    try:
        with httpx.Client(follow_redirects=False, trust_env=False, timeout=FETCH_TIMEOUT) as client:
            with client.stream("GET", client_id, headers={"Accept": "application/json"}) as response:
                if response.status_code != 200:
                    raise OAuthProblem("invalid_client", "client_id's metadata couldn't be fetched.")
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_METADATA_BYTES:
                        raise OAuthProblem("invalid_client", "client_id's metadata is too large.")
    except httpx.HTTPError:
        raise OAuthProblem("invalid_client", "client_id's metadata couldn't be fetched.") from None
    try:
        document = json.loads(body)
    except ValueError:
        raise OAuthProblem("invalid_client", "client_id's metadata isn't JSON.") from None
    if not isinstance(document, dict) or document.get("client_id") != client_id:
        raise OAuthProblem("invalid_client", "client_id's metadata doesn't name itself.")
    return _client_from_fields(client_id, document.get("client_name"), document.get("redirect_uris"))


def _client_from_fields(client_id: str, name, redirect_uris) -> dict:
    if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > MAX_REDIRECT_URIS:
        raise OAuthProblem("invalid_client_metadata", f"redirect_uris must list 1 to {MAX_REDIRECT_URIS} URIs.")
    if not all(isinstance(u, str) and valid_redirect_uri(u) for u in redirect_uris):
        raise OAuthProblem("invalid_redirect_uri",
                           "Every redirect URI must be https, or http to localhost.")
    name = name if isinstance(name, str) and name.strip() else urlsplit(redirect_uris[0]).hostname
    return {"client_id": client_id, "name": str(name).strip()[:MAX_CLIENT_NAME], "redirect_uris": redirect_uris}


# Tests replace this to avoid the network.
metadata_fetcher: Callable[[str], dict] = fetch_client_metadata


def resolve_client(client_id: str) -> dict:
    """{client_id, name, redirect_uris} for a registered or metadata-document client."""
    now = time.time()
    with shared_db.connection() as conn:
        row = conn.execute("SELECT kind, name, redirect_uris, fetched_at, owner_user_id FROM oauth_clients "
                           "WHERE client_id = ?", (client_id,)).fetchone()
    if row and (row[0] == "dcr" or now - row[3] < CLIENT_CACHE_TTL):
        return {"client_id": client_id, "name": row[1], "redirect_uris": json.loads(row[2]),
                "kind": row[0], "owner_user_id": row[4]}
    if not client_id.startswith("https://"):
        raise OAuthProblem("invalid_client", "Unknown client_id.")
    client = metadata_fetcher(client_id)
    with shared_db.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO oauth_clients (client_id, kind, name, redirect_uris, fetched_at) "
            "VALUES (?, 'cimd', ?, ?, ?)",
            (client_id, client["name"], json.dumps(client["redirect_uris"]), now))
    return dict(client, kind="cimd", owner_user_id=None)


# ---- one connection, one user (CORE-45) --------------------------------------------

def _client_owner(conn, client_id: str):
    """(kind, owner_user_id) for a known client, or (None, None)."""
    row = conn.execute("SELECT kind, owner_user_id FROM oauth_clients WHERE client_id = ?",
                       (client_id,)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def _client_allows(conn, client_id: str, user_id: str, claim: bool = False) -> bool:
    """Whether `user_id` may hold a connection through this client.

    Metadata-document clients are shared: always yes. A registered (dcr) client belongs
    to one user; with claim=True an unowned one becomes this user's, in the caller's
    transaction, so two first approvals racing can't both win.
    """
    kind, owner = _client_owner(conn, client_id)
    if kind != "dcr":
        return True
    if owner is None and claim:
        conn.execute("UPDATE oauth_clients SET owner_user_id = ? WHERE client_id = ? AND owner_user_id IS NULL",
                     (user_id, client_id))
        owner = _client_owner(conn, client_id)[1]
    return owner is None or owner == user_id


def _family_is_only(conn, family_id: str, user_id: str) -> bool:
    """True if every code and token already in the family belongs to `user_id`."""
    users = {row[0] for row in conn.execute(
        "SELECT DISTINCT user_id FROM assistant_tokens WHERE parent_id = ?", (family_id,))}
    users |= {row[0] for row in conn.execute(
        "SELECT DISTINCT user_id FROM oauth_codes WHERE family_id = ?", (family_id,))}
    return users <= {user_id}


# ---- PKCE and tokens -----------------------------------------------------------

def pkce_matches(verifier: str, challenge: str) -> bool:
    if not isinstance(verifier, str) or not _VERIFIER.match(verifier):
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return secrets.compare_digest(expected, challenge or "")


def _parse_scopes(scope: Optional[str]) -> List[str]:
    if not scope:
        return list(assistant_tokens.SCOPES)
    wanted = scope.split()
    if not wanted or set(wanted) - set(assistant_tokens.SCOPES):
        raise OAuthProblem("invalid_scope", "Scopes are read, write and generate.")
    return [s for s in assistant_tokens.SCOPES if s in wanted]


def _issue(conn, user_id: str, client: dict, scopes: List[str], family_id: str) -> dict:
    """Mint an access + refresh pair in `family_id` for `user_id`.

    Callers check _family_is_only first; this asserts it again so no path can mint into
    a family that holds another user's rows (CORE-45).
    """
    if not _family_is_only(conn, family_id, user_id):
        raise RuntimeError("OAuth token family holds another user's rows")
    access = assistant_tokens.insert(conn, user_id=user_id, name=client["name"], scopes=scopes,
                                     ttl_seconds=ACCESS_TTL, kind="access", source="oauth",
                                     client_id=client["client_id"], parent_id=family_id)
    refresh = assistant_tokens.insert(conn, user_id=user_id, name=client["name"], scopes=scopes,
                                      ttl_seconds=REFRESH_TTL, kind="refresh", source="oauth",
                                      client_id=client["client_id"], parent_id=family_id)
    return {"access_token": access["token"], "token_type": "Bearer", "expires_in": ACCESS_TTL,
            "refresh_token": refresh["token"], "scope": " ".join(scopes)}


def _revoke_family(conn, family_id: str) -> None:
    conn.execute("UPDATE assistant_tokens SET revoked_at = ? WHERE parent_id = ? AND revoked_at IS NULL",
                 (time.time(), family_id))


def _user_can_sign_in(conn, user_id: str) -> bool:
    row = conn.execute("SELECT is_active FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row or not row[0]:
        return False
    return not (plugins.enabled() and holds.has_holds(user_id, conn))


def _purge(conn, now: float) -> None:
    """No scheduler in core, so expired rows go whenever a token is exchanged."""
    conn.execute("DELETE FROM oauth_requests WHERE expires_at < ?", (now - 86400,))
    conn.execute("DELETE FROM oauth_codes WHERE expires_at < ?", (now - 86400,))
    conn.execute("DELETE FROM oauth_clients WHERE kind = 'cimd' AND fetched_at < ?", (now - 30 * 86400,))


def exchange_code(code: str, redirect_uri: str, client_id: str, verifier: str) -> dict:
    """Code + verifier -> tokens. A code is spent on first presentation, valid or not.

    Problems are raised only after the transaction commits: marking the code used and
    revoking what a replayed code issued must stick even though the request fails.
    """
    now = time.time()
    problem, result = None, None
    with shared_db.connection() as conn:
        _purge(conn, now)
        row = conn.execute(
            "SELECT user_id, client_id, client_name, redirect_uri, code_challenge, scopes, family_id, "
            "expires_at, used_at FROM oauth_codes WHERE code_hash = ?", (_hash(code or ""),)).fetchone()
        if row is None:
            problem = OAuthProblem("invalid_grant", "The code is invalid.")
        else:
            user_id, row_client, name, row_redirect, challenge, scopes, family_id, expires_at, used_at = row
            if used_at is not None:
                # A code used twice: someone else may hold it. Revoke what it issued.
                _revoke_family(conn, family_id)
                problem = OAuthProblem("invalid_grant", "The code has already been used.")
            else:
                conn.execute("UPDATE oauth_codes SET used_at = ? WHERE code_hash = ?", (now, _hash(code)))
                if expires_at < now:
                    problem = OAuthProblem("invalid_grant", "The code has expired.")
                elif client_id != row_client or redirect_uri != row_redirect:
                    problem = OAuthProblem("invalid_grant", "The code was issued to another client or redirect URI.")
                elif not pkce_matches(verifier, challenge):
                    problem = OAuthProblem("invalid_grant", "The code verifier doesn't match.")
                elif not _user_can_sign_in(conn, user_id):
                    problem = OAuthProblem("invalid_grant", "This account can't be used right now.")
                elif not _family_is_only(conn, family_id, user_id):
                    _revoke_family(conn, family_id)
                    problem = OAuthProblem("invalid_grant", "The code is invalid.")
                elif not _client_allows(conn, row_client, user_id):
                    problem = OAuthProblem("invalid_grant", OTHER_ACCOUNT)
                else:
                    result = _issue(conn, user_id, {"client_id": row_client, "name": name},
                                    json.loads(scopes), family_id)
    if problem is not None:
        raise problem
    return result


def refresh(refresh_token: str, client_id: str) -> dict:
    """Rotate a refresh token. Presenting a rotated one again revokes the connection."""
    now = time.time()
    problem, result = None, None
    with shared_db.connection() as conn:
        _purge(conn, now)
        row = conn.execute(
            "SELECT id, user_id, client_id, name, scopes, parent_id, expires_at, revoked_at "
            "FROM assistant_tokens WHERE token_hash = ? AND kind = 'refresh' AND source = 'oauth'",
            (_hash(refresh_token or ""),)).fetchone()
        if row is None:
            problem = OAuthProblem("invalid_grant", "The refresh token is invalid.")
        else:
            token_id, user_id, row_client, name, scopes, family_id, expires_at, revoked_at = row
            if revoked_at is not None:
                # A rotated refresh token came back: it was copied. End the whole connection.
                _revoke_family(conn, family_id)
                problem = OAuthProblem("invalid_grant", "The refresh token has been used or revoked.")
            elif expires_at < now or row_client != client_id:
                problem = OAuthProblem("invalid_grant", "The refresh token is invalid.")
            elif not _user_can_sign_in(conn, user_id):
                problem = OAuthProblem("invalid_grant", "This account can't be used right now.")
            elif not _family_is_only(conn, family_id, user_id):
                # Another user's row in this connection: nothing in it can be trusted.
                _revoke_family(conn, family_id)
                problem = OAuthProblem("invalid_grant", "The refresh token is invalid.")
            elif not _client_allows(conn, row_client, user_id, claim=True):
                # claim=True: a connection made before CORE-45 gives its unowned
                # registered client to the user already holding it.
                problem = OAuthProblem("invalid_grant", OTHER_ACCOUNT)
            else:
                conn.execute("UPDATE assistant_tokens SET revoked_at = ? WHERE id = ?", (now, token_id))
                # One listed connection per family: the access token being replaced is
                # deleted, not revoked, so the Connect page shows one row, not one per hour.
                conn.execute("DELETE FROM assistant_tokens WHERE parent_id = ? AND kind = 'access'", (family_id,))
                result = _issue(conn, user_id, {"client_id": row_client, "name": name},
                                json.loads(scopes), family_id)
    if problem is not None:
        raise problem
    return result


def revoke_token(token: str) -> None:
    with shared_db.connection() as conn:
        row = conn.execute("SELECT parent_id FROM assistant_tokens WHERE token_hash = ? AND source = 'oauth'",
                           (_hash(token or ""),)).fetchone()
        if row and row[0]:
            _revoke_family(conn, row[0])


# ---- authorize and approve ------------------------------------------------------

def start_authorization(params: Dict[str, str]) -> str:
    """Validate an authorization request and store it. Returns the Web consent URL.

    Raises OAuthProblem with `redirectable` set when the error may go back to the
    client (RFC 6749 §4.1.2.1); client and redirect URI problems never redirect.
    """
    client_id, redirect_uri = params.get("client_id") or "", params.get("redirect_uri") or ""
    client = resolve_client(client_id)
    if not redirect_matches(client["redirect_uris"], redirect_uri):
        raise OAuthProblem("invalid_request", "redirect_uri isn't one this client registered.")

    def back(error, description):
        problem = OAuthProblem(error, description)
        problem.redirect = _with_query(redirect_uri, {"error": error, "error_description": description,
                                                      "state": params.get("state")})
        return problem

    if params.get("response_type") != "code":
        raise back("unsupported_response_type", "Only response_type=code is supported.")
    challenge = params.get("code_challenge") or ""
    if params.get("code_challenge_method") != "S256" or not 43 <= len(challenge) <= 128:
        raise back("invalid_request", "PKCE with code_challenge_method=S256 is required.")
    if params.get("resource") and params["resource"].rstrip("/") != resource_url():
        raise back("invalid_target", "resource must be this server's MCP URL.")
    try:
        scopes = _parse_scopes(params.get("scope"))
    except OAuthProblem as e:
        raise back(e.error, e.description)
    if not web_url():
        raise OAuthProblem("server_error", "AFTERCARE_WEB_URL isn't set, so there is nowhere to sign in.")

    request_id = secrets.token_urlsafe(24)
    with shared_db.connection() as conn:
        conn.execute(
            "INSERT INTO oauth_requests (id, client_id, client_name, redirect_uri, code_challenge, scopes, "
            "state, expires_at, used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
            (request_id, client["client_id"], client["name"], redirect_uri, challenge, json.dumps(scopes),
             params.get("state"), time.time() + REQUEST_TTL))
    return f"{web_url()}/?{urlencode({'authorize': request_id})}"


def _with_query(uri: str, values: dict) -> str:
    values = {k: v for k, v in values.items() if v is not None}
    return uri + ("&" if "?" in uri else "?") + urlencode(values)


def _pending(conn, request_id: str):
    return conn.execute(
        "SELECT client_id, client_name, redirect_uri, code_challenge, scopes, state, expires_at "
        "FROM oauth_requests WHERE id = ? AND used_at IS NULL AND expires_at > ?",
        (request_id, time.time())).fetchone()


def describe_request(request_id: str, user_id: str) -> dict:
    """What the consent screen shows. Refuses a registered client owned by someone else."""
    with shared_db.connection() as conn:
        row = _pending(conn, request_id)
        if row is None:
            raise HTTPException(status_code=404, detail="This sign-in request has expired. Start again from your assistant.")
        if not _client_allows(conn, row[0], user_id):
            raise HTTPException(status_code=403, detail=OTHER_ACCOUNT)
    client_id, name, redirect_uri, _, scopes, _, expires_at = row
    return {"client_name": name, "redirect_host": urlsplit(redirect_uri).hostname,
            "scopes": json.loads(scopes), "expires_in": int(expires_at - time.time())}


def approve(request_id: str, user_id: str, allow: bool) -> dict:
    """Consume a pending request as `user_id`; return where to send the browser."""
    now = time.time()
    with shared_db.connection() as conn:
        row = _pending(conn, request_id)
        if row is None:
            raise HTTPException(status_code=404, detail="This sign-in request has expired. Start again from your assistant.")
        client_id, name, redirect_uri, challenge, scopes, state, _ = row
        # Before the request is consumed: another account's client leaves it untouched.
        # Raising here rolls back, so a first approval's claim and its code go together.
        if not _client_allows(conn, client_id, user_id, claim=allow):
            raise HTTPException(status_code=403, detail=OTHER_ACCOUNT)
        conn.execute("UPDATE oauth_requests SET used_at = ? WHERE id = ?", (now, request_id))
        if not allow:
            return {"redirect_url": _with_query(redirect_uri, {"error": "access_denied", "state": state,
                                                               "iss": api_url()})}
        code = secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO oauth_codes (code_hash, user_id, client_id, client_name, redirect_uri, code_challenge, "
            "scopes, family_id, expires_at, used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
            (_hash(code), user_id, client_id, name, redirect_uri, challenge, scopes, str(uuid.uuid4()),
             now + CODE_TTL))
    return {"redirect_url": _with_query(redirect_uri, {"code": code, "state": state, "iss": api_url()})}


def register_client(body: dict) -> dict:
    client_id = "lcc_" + secrets.token_urlsafe(16)
    method = body.get("token_endpoint_auth_method", "none")
    if method != "none":
        raise OAuthProblem("invalid_client_metadata", "Only public clients (token_endpoint_auth_method none).")
    client = _client_from_fields(client_id, body.get("client_name"), body.get("redirect_uris"))
    now = time.time()
    with shared_db.connection() as conn:
        conn.execute("INSERT INTO oauth_clients (client_id, kind, name, redirect_uris, fetched_at) "
                     "VALUES (?, 'dcr', ?, ?, ?)", (client_id, client["name"], json.dumps(client["redirect_uris"]), now))
    return {"client_id": client_id, "client_id_issued_at": int(now), "client_name": client["name"],
            "redirect_uris": client["redirect_uris"], "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}


def server_metadata() -> dict:
    api = api_url()
    return {
        "issuer": api,
        "authorization_endpoint": f"{api}/oauth/authorize",
        "token_endpoint": f"{api}/oauth/token",
        "registration_endpoint": f"{api}/oauth/register",
        "revocation_endpoint": f"{api}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": list(assistant_tokens.SCOPES),
        "client_id_metadata_document_supported": True,
    }


# ---- routes --------------------------------------------------------------------

def _error_response(problem: OAuthProblem, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": problem.error, "error_description": problem.description}, status_code=status,
                        headers={"Cache-Control": "no-store"})


_ERROR_PAGE = """<!doctype html><meta charset="utf-8"><title>Can't connect</title>
<body style="font-family:sans-serif;max-width:32rem;margin:4rem auto">
<h1>This assistant can't connect</h1><p>{message}</p>
<p>Go back to your assistant and try again, or connect it with a token from the App Aftercare web app.</p></body>"""


class ApproveRequest(BaseModel):
    request_id: str = Field(..., max_length=100)
    allow: bool


def build_router(limiter, ip_key, ensure_user_context) -> APIRouter:
    """The OAuth routes. main.py hands over its limiter and auth dependency (no cycle)."""
    router = APIRouter()

    @router.get("/.well-known/oauth-authorization-server")
    @limiter.limit("60/minute", key_func=ip_key)
    async def _metadata(request: Request):
        _enabled_or_404()
        return JSONResponse(server_metadata())

    @router.get("/oauth/authorize")
    @limiter.limit("30/minute", key_func=ip_key)
    async def _authorize(request: Request):
        _enabled_or_404()
        try:
            consent_url = await run_in_threadpool(start_authorization, dict(request.query_params))
        except OAuthProblem as problem:
            redirect = getattr(problem, "redirect", None)
            if redirect:
                return RedirectResponse(redirect, status_code=302)
            from html import escape
            return HTMLResponse(_ERROR_PAGE.format(message=escape(problem.description)), status_code=400)
        return RedirectResponse(consent_url, status_code=302)

    @router.post("/oauth/token")
    @limiter.limit("30/minute", key_func=ip_key)
    async def _token(request: Request):
        _enabled_or_404()
        form = await request.form()
        grant = form.get("grant_type")
        try:
            if grant == "authorization_code":
                result = await run_in_threadpool(exchange_code, form.get("code"), form.get("redirect_uri"),
                                                 form.get("client_id"), form.get("code_verifier"))
            elif grant == "refresh_token":
                result = await run_in_threadpool(refresh, form.get("refresh_token"), form.get("client_id"))
            else:
                raise OAuthProblem("unsupported_grant_type", "Use authorization_code or refresh_token.")
        except OAuthProblem as problem:
            return _error_response(problem)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.post("/oauth/register")
    @limiter.limit("10/hour", key_func=ip_key)
    async def _register(request: Request):
        _enabled_or_404()
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _error_response(OAuthProblem("invalid_client_metadata", "Send the client metadata as JSON."))
        try:
            return JSONResponse(await run_in_threadpool(register_client, body), status_code=201)
        except OAuthProblem as problem:
            return _error_response(problem)

    @router.post("/oauth/revoke")
    @limiter.limit("30/minute", key_func=ip_key)
    async def _revoke(request: Request):
        _enabled_or_404()
        form = await request.form()
        await run_in_threadpool(revoke_token, form.get("token"))
        return JSONResponse({})  # always 200 (RFC 7009 §2.2)

    @router.get("/api/v2/oauth/requests/{request_id}")
    async def _describe(request_id: str, user_id: str = Depends(ensure_user_context)):
        """What Web's consent screen shows: who is asking, where it returns, for what."""
        _enabled_or_404()
        return await run_in_threadpool(describe_request, request_id, user_id)

    @router.post("/api/v2/oauth/approve")
    async def _approve(body: ApproveRequest, user_id: str = Depends(ensure_user_context)):
        """Allow or deny a pending request as the logged-in user. Only Web calls this."""
        _enabled_or_404()
        return await run_in_threadpool(approve, body.request_id, user_id, body.allow)

    return router


PUBLIC_PATHS = ("/.well-known/oauth-authorization-server", "/oauth/authorize", "/oauth/token",
                "/oauth/register", "/oauth/revoke")
