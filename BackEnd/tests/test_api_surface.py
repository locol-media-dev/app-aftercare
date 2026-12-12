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

import config_manager
import main
from models import ChannelConfigUpdate, LLMConfigUpdate, PromptConfigUpdate


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
def test_api_docs_are_off_by_default(path):
    assert TestClient(main.app).get(path).status_code == 404


def test_the_openapi_document_stays_published():
    response = TestClient(main.app).get("/openapi.json")
    assert response.status_code == 200 and "/api/get-projects/" in response.json()["paths"]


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
    lambda: config_manager.update_llm("does-not-exist", LLMConfigUpdate(name="x")),
    lambda: config_manager.delete_llm("does-not-exist"),
    lambda: config_manager.update_channel("does-not-exist", ChannelConfigUpdate(guidance="x")),
    lambda: config_manager.delete_channel("does-not-exist"),
    lambda: config_manager.update_prompt("does-not-exist", PromptConfigUpdate(name="x")),
    lambda: config_manager.delete_prompt("does-not-exist"),
], ids=["update-llm", "delete-llm", "update-channel", "delete-channel", "update-template", "delete-template"])
def test_unknown_config_ids_are_404(user_db, call):
    with pytest.raises(HTTPException) as err:
        call()
    assert err.value.status_code == 404


def test_known_config_ids_still_update(user_db):
    assert config_manager.update_llm("default", LLMConfigUpdate(name="Renamed"))["success"] is True
    assert config_manager.update_llm("default", LLMConfigUpdate())["success"] is True   # no change, still found
