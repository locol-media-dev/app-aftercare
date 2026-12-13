"""Step 6, D5-D7: voices behind /api/v2/voices, the project's voice on the project,
defaults:restore that only adds, LLM URL validation and the editor's templates as JSON
(04a §2.4-2.6, §5). Each test names the requirement or flaw it holds in place.
"""
import pytest
from fastapi.testclient import TestClient

import db_manager
import find_your_voice as fyv
import main
from drafting_helpers import idea, seed_project

ENOUGH = "I write the way I talk. Short sentences, plain words. " * 8


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def api(registered_user, jwt_keys):
    from jwt_utils import create_jwt_token
    user_id = registered_user()
    with db_manager.user_context(user_id):
        seed_project("p1", [idea("a", "Reddit", "First")], name="Bakery")
    http = TestClient(main.app)
    http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
    http.user_id = user_id
    return http


# ---- voices -----------------------------------------------------------------------------

def test_voice_crud(api):
    r = api.post("/api/v2/voices", json={"name": " Warm ", "voice_prompt": "Write warmly."})
    assert r.status_code == 201 and r.json()["name"] == "Warm"
    vid = r.json()["id"]
    assert [v["id"] for v in api.get("/api/v2/voices").json()["items"]] == [vid]
    r = api.patch(f"/api/v2/voices/{vid}", json={"prompt": "Write very warmly."})
    assert r.json()["prompt"] == "Write very warmly." and r.json()["name"] == "Warm"
    assert api.delete(f"/api/v2/voices/{vid}").status_code == 204
    assert api.get("/api/v2/voices").json()["items"] == []


def test_unknown_voice_is_404_everywhere(api):
    """A-004, GEN-API-004."""
    for method in ("get", "delete"):
        r = getattr(api, method)("/api/v2/voices/nope")
        assert r.status_code == 404 and r.json()["code"] == "voice_not_found"
    assert api.patch("/api/v2/voices/nope", json={"name": "x"}).status_code == 404


@pytest.mark.parametrize("body", [{"name": "", "prompt": "p"}, {"name": "x" * 81, "prompt": "p"},
                                  {"name": "ok", "prompt": ""}, {"name": "ok", "prompt": "p" * 5001},
                                  {"name": "ok", "prompt": "p", "extra": 1}])
def test_voice_limits_hold_for_rest_too(api, body):
    """VOICE-FR: the 80 / 5,000 limits the MCP tools had now hold in the domain."""
    assert api.post("/api/v2/voices", json=body).status_code == 422
    assert api.get("/api/v2/voices").json()["items"] == []


def test_a_deleted_voice_reads_as_none_on_the_project(api):
    vid = api.post("/api/v2/voices", json={"name": "Warm", "prompt": "Warmly."}).json()["id"]
    assert api.patch("/api/v2/projects/p1", json={"voice_id": vid}).json()["voice_id"] == vid
    api.delete(f"/api/v2/voices/{vid}")
    assert api.get("/api/v2/projects/p1").json()["voice_id"] is None


def test_analyse(api, monkeypatch):
    class FakeLLM:
        def __init__(self, *a, **k):
            pass

        async def invoke(self, prompt):
            class R:
                output = "Write plainly."
            return R()

    monkeypatch.setattr(fyv, "LLM", FakeLLM)
    r = api.post("/api/v2/voices:analyse", json={"samples": ENOUGH})
    assert r.status_code == 200 and r.json()["suggested_prompt"] == "Write plainly."
    r = api.post("/api/v2/voices:analyse", json={"samples": "short"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_samples"


def test_old_voice_and_template_routes_are_gone(api):
    for method, path in [("get", "/api/voices"), ("post", "/api/findYourVoice"),
                         ("get", "/api/projects/p1/voice"), ("get", "/api/get-prompt-templates/reddit")]:
        assert getattr(api, method)(path).status_code in (404, 405), path


# ---- defaults:restore -----------------------------------------------------------------------

def test_restore_adds_missing_rows_only(api):
    """F-16, BR-TMPL-01 (L-09): nothing is updated or deleted."""
    assert api.post("/api/v2/llms", json={"id": "mine", "name": "Mine", "APIstyle": "openai",
                                          "APIkey": "sk-mine", "model": "m"}).status_code == 201
    channels = api.get("/api/v2/channels").json()["items"]
    gone = channels[0]["id"]
    renamed = channels[1]
    assert api.delete(f"/api/v2/channels/{gone}").status_code == 204
    api.patch(f"/api/v2/channels/{renamed['id']}", json={"name": renamed["name"] + " (mine)"})

    r = api.post("/api/v2/defaults:restore", json={"kinds": ["channels", "llms", "templates"]})
    assert r.status_code == 200 and r.json()["added"]["channels"] == 1
    assert r.json()["added"]["llms"] == 0 and r.json()["added"]["templates"] == 0
    names = {c["id"]: c["name"] for c in api.get("/api/v2/channels").json()["items"]}
    assert gone in names and names[renamed["id"]] == renamed["name"] + " (mine)"
    assert "mine" in [l["id"] for l in api.get("/api/v2/llms").json()["items"]]


def test_restore_refuses_unknown_kinds_and_get(api):
    assert api.post("/api/v2/defaults:restore", json={"kinds": ["everything"]}).status_code == 422
    assert api.get("/api/v2/defaults:restore").status_code == 405


# ---- LLM URLs ------------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "not a url", "http://"])
def test_llm_url_must_be_http(api, url):
    """A-044, LLM-FR-003 (API-GAP-30)."""
    r = api.post("/api/v2/llms", json={"id": "bad", "name": "Bad", "APIstyle": "openai", "APIkey": "x",
                                       "APIurl": url, "model": "m"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_url"
    assert "bad" not in [l["id"] for l in api.get("/api/v2/llms").json()["items"]]


def test_llm_url_update_is_checked_but_an_unchanged_url_is_not(api, monkeypatch):
    monkeypatch.setenv("AFTERCARE_LLM_URL_DENY_PRIVATE", "true")
    with db_manager.user_context(api.user_id):
        conn = db_manager.get_db_connection()
        conn.execute("UPDATE llms SET APIurl = 'http://bifrost:8080/v1' WHERE id = 'default'")
        conn.commit()
        conn.close()
    assert api.patch("/api/v2/llms/default", json={"name": "Renamed", "APIurl": "http://bifrost:8080/v1"}).status_code == 200
    r = api.patch("/api/v2/llms/default", json={"APIurl": "http://sqlite-web:8080"})
    assert r.status_code == 422


def test_private_hosts_denied_only_when_configured(monkeypatch):
    from fastapi import HTTPException
    from llm_urls import check_llm_url
    check_llm_url("http://localhost:11434/v1")          # personal: a local model server
    monkeypatch.setenv("AFTERCARE_LLM_URL_DENY_PRIVATE", "true")
    for url in ("http://localhost:11434", "http://bifrost:8080", "http://10.0.0.5/v1", "http://[::1]/"):
        with pytest.raises(HTTPException):
            check_llm_url(url)
    with pytest.raises(HTTPException):
        check_llm_url("https://llm.example.com/v1", resolver=lambda h: ["192.168.1.9"])
    check_llm_url("https://api.example.com/v1", resolver=lambda h: ["93.184.216.34"])


# ---- editor templates ------------------------------------------------------------------------

def test_editor_templates_are_a_json_array(api):
    """A-027, TMPL-API-001: by channel id or name; tags are a list."""
    by_name = api.get("/api/v2/channels/Reddit/templates")
    assert by_name.status_code == 200 and isinstance(by_name.json(), list) and by_name.json()
    first = by_name.json()[0]
    assert {"id", "name", "template", "tags"} <= set(first) and isinstance(first["tags"], list)
    assert api.get("/api/v2/channels/reddit/templates").json() == by_name.json()
    assert api.get("/api/v2/channels/nope/templates").status_code == 404
