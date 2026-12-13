"""The v2 refactor's step 1, "safety first" (04a §8): what the API no longer exposes.

- FastAPI's interactive docs are off unless AFTERCARE_API_DOCS_ENABLED (API-GAP-20); the
  OpenAPI document stays published (GEN-API-009).
- GET /api/load-buttons/{button}, a GET that replaced LLMs and channels, is gone (L-09).
- Updating or deleting an LLM, channel or template the user doesn't have is a 404
  (API-GAP-08, LLM-FR-002), not a success that changed nothing.
"""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import main
from domains.channels import public as channels
from domains.llm import public as llms


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
def test_api_docs_are_off_by_default(path):
    assert TestClient(main.app).get(path).status_code == 404


def test_the_openapi_document_stays_published():
    response = TestClient(main.app).get("/openapi.json")
    assert response.status_code == 200 and "/api/v2/projects" in response.json()["paths"]


def test_api_docs_flag(monkeypatch):
    monkeypatch.delenv("AFTERCARE_API_DOCS_ENABLED", raising=False)
    assert main.api_docs_urls() == {"docs_url": None, "redoc_url": None, "openapi_url": "/openapi.json"}
    monkeypatch.setenv("AFTERCARE_API_DOCS_ENABLED", "true")
    assert main.api_docs_urls() == {"docs_url": "/docs", "redoc_url": "/redoc",
                                    "openapi_url": "/openapi.json"}


def test_the_plugin_contract_can_still_read_the_openapi_document():
    """scripts/generate_plugin_contract.py calls app.openapi() in-process, docs off or on."""
    from plugins.service_api import PREFIX
    assert any(path.startswith(PREFIX + "/") for path in main.app.openapi()["paths"])


def test_the_seed_resync_route_is_gone():
    # Without a token: a route that existed would answer 401, not 404.
    for button in ("llms", "prompts", "kb"):
        assert TestClient(main.app).get(f"/api/load-buttons/{button}").status_code == 404
    assert not any(getattr(r, "path", "").startswith("/api/load-buttons") for r in main.app.routes)


@pytest.mark.parametrize("call", [
    lambda: llms.update_llm("does-not-exist", {"name": "x"}),
    lambda: llms.delete_llm("does-not-exist"),
    lambda: channels.update_channel("does-not-exist", {"guidance": "x"}),
    lambda: channels.delete_channel("does-not-exist", None),
    lambda: channels.update_template("does-not-exist", {"name": "x"}),
    lambda: channels.delete_template("does-not-exist"),
], ids=["update-llm", "delete-llm", "update-channel", "delete-channel", "update-template", "delete-template"])
def test_unknown_config_ids_are_404(user_db, call):
    with pytest.raises(HTTPException) as err:
        call()
    assert err.value.status_code == 404


def test_known_config_ids_still_update(user_db):
    assert llms.update_llm("default", {"name": "Renamed"})["name"] == "Renamed"
    assert llms.update_llm("default", {})["name"] == "Renamed"   # no change, still found


# Outside /api/v2 by design (GEN-API-011): the public auth routes, MCP and the plugin
# service API. Anything else under /api/ must be versioned (A-016, step 9).
UNVERSIONED_OK = {"/api/register-user", "/api/login-user", "/api/holds/redeem", "/api/holds/resend-link"}
UNVERSIONED_OK_PREFIXES = ("/api/plugin/v1/", "/api/mcp")


def test_every_app_route_is_versioned(monkeypatch):
    monkeypatch.setenv("AFTERCARE_MCP_ENABLED", "true")
    monkeypatch.setenv("AFTERCARE_MCP_OAUTH_ENABLED", "true")
    from fastapi.routing import APIRoute
    stray = sorted(r.path for r in main.app.routes
                   if isinstance(r, APIRoute) and r.path.startswith("/api/")
                   and not r.path.startswith("/api/v2/") and r.path not in UNVERSIONED_OK
                   and not r.path.startswith(UNVERSIONED_OK_PREFIXES))
    assert not stray, f"unversioned app routes: {stray}"
