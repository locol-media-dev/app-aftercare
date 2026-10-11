"""Every /api route must require a token.

This is the guard that /api/current-user needed and did not have: it sat
unauthenticated among 47 routes that were not, and nothing failed. Adding a route
without the dependency now breaks this test, which forces the decision to be
deliberate rather than silent.
"""

import main
import pytest
from plugins.service_api import ensure_plugin_client
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

# The only routes that legitimately take no token: you cannot hold one yet. All are
# rate-limited in main.py since they are reachable by anyone. Adding to this list
# should be a conscious act, reviewed as such.
PUBLIC_ROUTES = {
    "/api/register-user",   # 5/hour
    "/api/login-user",      # 10/minute
    # 10/minute. Opened from an emailed link by someone whose account is held, so
    # they cannot log in to get a token. Lifts only the one hold its single-use,
    # hash-stored token names, and answers every failure identically (CORE-08).
    "/api/holds/redeem",
    # 5/minute per IP, plus 3 per account per day. A held account can't log in, so it
    # proves the correct password with a 15-minute, hash-stored hold session from its
    # login response instead. Mints only the named hold's link; answers generically
    # (CORE-14).
    "/api/holds/resend-link",
}


def _api_routes():
    return [
        route for route in main.app.routes
        if isinstance(route, APIRoute) and route.path.startswith("/api/")
    ]


def test_there_are_api_routes_to_check():
    # Guards against the inventory test passing vacuously if the import or the
    # route-filtering predicate ever breaks.
    assert len(_api_routes()) > 40


@pytest.mark.parametrize("route", _api_routes(), ids=lambda r: r.path)
def test_api_route_requires_authentication(route):
    if route.path in PUBLIC_ROUTES:
        return

    dependencies = [d.call for d in route.dependant.dependencies]
    user_auth = main.ensure_user_context in dependencies
    plugin_auth = ensure_plugin_client in dependencies
    assert user_auth or plugin_auth, (
        f"{route.path} has no ensure_user_context dependency, so it is reachable "
        f"without a token. Add Depends(ensure_user_context), or add the path to "
        f"PUBLIC_ROUTES in this test if it is genuinely meant to be public."
    )
    # Two kinds of principal, never both on one route: a user (JWT, per-user DB) or a
    # plugin (service token, shared tables only). See plugins/service_api.py.
    assert not (user_auth and plugin_auth), f"{route.path} accepts both a user and a plugin token"
    if route.path.startswith("/api/plugin/"):
        assert plugin_auth, f"{route.path} is under /api/plugin/ but lacks ensure_plugin_client"
    else:
        assert user_auth, f"{route.path} uses plugin auth outside /api/plugin/"


def test_public_routes_all_exist():
    paths = {route.path for route in _api_routes()}
    assert PUBLIC_ROUTES <= paths, (
        f"PUBLIC_ROUTES names routes that no longer exist: {PUBLIC_ROUTES - paths}"
    )


def test_current_user_endpoint_is_gone():
    """Removed rather than authenticated - it only ever echoed the caller's own id."""
    assert "/api/current-user" not in {route.path for route in _api_routes()}
    assert TestClient(main.app).get("/api/current-user").status_code == 404


def test_authenticated_route_rejects_a_missing_token():
    # 401, not 403: FastAPI's HTTPBearer returns HTTP_401_UNAUTHORIZED with a
    # WWW-Authenticate header. Older versions returned 403 and much of the
    # documentation still says so.
    response = TestClient(main.app).get("/api/get-projects/")
    assert response.status_code == 401
    assert response.headers.get("WWW-Authenticate") == "Bearer"


def test_authenticated_route_rejects_a_malformed_token(jwt_keys):
    response = TestClient(main.app).get(
        "/api/get-projects/", headers={"Authorization": "Bearer not-a-real-token"}
    )
    assert response.status_code == 401
