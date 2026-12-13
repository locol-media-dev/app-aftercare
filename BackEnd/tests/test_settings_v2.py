"""The contract gaps the benchmark's rebuild-only checks found after step 7 (04a §9):
channels, templates and LLMs under /api/v2 (D6, D7), required If-Match (A-006), paged
lists (A-007), gated areas 404 everywhere with GET /api/v2/features (A-008), channel
delete with reassign (A-035) and the LLM connection test (A-045).
"""
import pytest
from fastapi.testclient import TestClient

import db_manager
import main
from drafting_helpers import idea, seed_project


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def api(registered_user, jwt_keys):
    from jwt_utils import create_jwt_token
    user_id = registered_user()
    with db_manager.user_context(user_id):
        seed_project("p1", [idea("a", "Reddit", "First"), idea("b", "Reddit", "Second")], name="Bakery")
    http = TestClient(main.app)
    http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
    http.user_id = user_id
    return http


def _channel_id(api, name):
    return next(c["id"] for c in api.get("/api/v2/channels").json()["items"] if c["name"] == name)


def _ideas(api, pid="p1"):
    body = api.get(f"/api/v2/projects/{pid}/ideas").json()
    return body["items"], body["version"]


# ---- A-006: writes need If-Match ---------------------------------------------------------

def test_idea_writes_without_if_match_are_428(api):
    for method, path, body in [("post", "/api/v2/projects/p1/ideas", {"title": "New"}),
                               ("patch", "/api/v2/projects/p1/ideas/a", {"title": "x"}),
                               ("delete", "/api/v2/projects/p1/ideas/a", None)]:
        kwargs = {"json": body} if body is not None else {}
        r = api.request(method.upper(), path, **kwargs)
        assert r.status_code == 428 and r.json()["code"] == "precondition_required", (method, r.text)
    assert len(_ideas(api)[0]) == 2


def test_no_token_is_401_before_if_match_is_checked():
    """A-001: every route that needs If-Match asks for the token first."""
    from fastapi.routing import APIRoute
    from api.v2.common import require_if_match

    def uses_if_match(dependant):
        return any(d.call is require_if_match or uses_if_match(d) for d in dependant.dependencies)
    routes = [r for r in main.app.routes if isinstance(r, APIRoute) and uses_if_match(r.dependant)]
    assert len(routes) >= 4
    http = TestClient(main.app)
    for route in routes:
        path = route.path.replace("{project_id}", "p1").replace("{idea_id}", "a")
        for method in route.methods:
            r = http.request(method, path, json={})
            assert r.status_code == 401, (method, route.path, r.status_code)


def test_stale_if_match_is_412_with_the_current_version(api):
    _, version = _ideas(api)
    r = api.patch("/api/v2/projects/p1/ideas/a", json={"title": "x"}, headers={"If-Match": f'"{version}"'})
    assert r.status_code == 200
    r = api.patch("/api/v2/projects/p1/ideas/b", json={"title": "y"}, headers={"If-Match": f'"{version}"'})
    assert r.status_code == 412
    assert r.json()["detail"]["version"] == _ideas(api)[1]


def test_profile_patch_without_if_match_is_428(api):
    r = api.patch("/api/v2/profile", json={"answers": {}})
    assert r.status_code == 428 and r.json()["code"] == "precondition_required"


# ---- A-007: paging -------------------------------------------------------------------------

def test_idea_list_pages_with_a_cursor(api):
    with db_manager.user_context(api.user_id):
        seed_project("p2", [idea(f"i{n:02d}", "Reddit", f"Idea {n}") for n in range(25)])
    seen, cursor, pages = [], None, 0
    while True:
        q = "?limit=10" + (f"&cursor={cursor}" if cursor else "")
        body = api.get(f"/api/v2/projects/p2/ideas{q}").json()
        seen += [i["id"] for i in body["items"]]
        pages += 1
        cursor = body.get("next_cursor")
        if not cursor:
            break
    assert pages == 3 and len(seen) == 25 == len(set(seen))
    assert len(api.get("/api/v2/projects/p2/ideas").json()["items"]) == 25  # no limit: all


def test_bad_cursor_and_limit_are_422(api):
    assert api.get("/api/v2/projects/p1/ideas?limit=10&cursor=nonsense").json()["code"] == "invalid_cursor"
    assert api.get("/api/v2/projects/p1/ideas?limit=0").status_code == 422
    assert api.get("/api/v2/projects?limit=201").status_code == 422


def test_project_list_pages(api):
    with db_manager.user_context(api.user_id):
        for n in range(3):
            seed_project(f"x{n}", [], name=f"X{n}")
    body = api.get("/api/v2/projects?limit=2").json()
    assert len(body["items"]) == 2 and body["next_cursor"]
    rest = api.get(f"/api/v2/projects?limit=2&cursor={body['next_cursor']}").json()
    assert len(rest["items"]) == 2 and not rest.get("next_cursor")


# ---- A-008: gated areas are 404 everywhere ----------------------------------------------

def test_features_and_my_apps_off(api, monkeypatch):
    from domains.app_health import public as app_health
    monkeypatch.setattr(app_health, "available", lambda: False)
    assert api.get("/api/v2/features").json()["app_health"] is False
    for path in ("/api/v2/apps", "/api/v2/scanners", "/api/v2/questionnaires/app"):
        assert api.get(path).status_code == 404, path


def test_features_needs_a_token():
    assert TestClient(main.app).get("/api/v2/features").status_code == 401


# ---- channels (D6) and A-035 -------------------------------------------------------------

def test_channel_crud(api):
    r = api.post("/api/v2/channels", json={"name": "Podcast", "content_types": ["episode"]})
    assert r.status_code == 201
    cid = r.json()["id"]
    assert api.get(f"/api/v2/channels/{cid}").json()["name"] == "Podcast"
    assert api.patch(f"/api/v2/channels/{cid}", json={"guidance": "Talk."}).json()["guidance"] == "Talk."
    assert api.post("/api/v2/channels", json={"name": "podcast"}).json()["code"] == "name_taken"
    assert api.delete(f"/api/v2/channels/{cid}").status_code == 204
    assert api.get(f"/api/v2/channels/{cid}").status_code == 404
    assert api.post("/api/v2/channels", json={"name": "X", "nope": 1}).status_code == 422


def test_deleting_a_channel_in_use_needs_reassign(api):
    reddit = _channel_id(api, "Reddit")
    blog = _channel_id(api, "Blog")
    r = api.delete(f"/api/v2/channels/{reddit}")
    assert r.status_code == 409 and r.json()["code"] == "in_use"
    assert api.delete(f"/api/v2/channels/{reddit}?reassign_to={reddit}").json()["code"] == "invalid_reassign_to"
    assert api.delete(f"/api/v2/channels/{reddit}?reassign_to=nope").status_code == 422
    _, before = _ideas(api)
    assert api.delete(f"/api/v2/channels/{reddit}?reassign_to={blog}").status_code == 204
    items, after = _ideas(api)
    assert {i["channel_id"] for i in items} == {blog} and after != before


def test_template_crud(api):
    r = api.post("/api/v2/templates", json={"name": "Short", "template": "Write {topic}.", "tags": ["reddit"]})
    assert r.status_code == 201
    tid = r.json()["id"]
    assert api.get(f"/api/v2/templates/{tid}").json()["name"] == "Short"
    assert api.patch(f"/api/v2/templates/{tid}", json={"name": "Shorter"}).json()["name"] == "Shorter"
    assert tid in [t["id"] for t in api.get("/api/v2/templates").json()["items"]]
    assert api.delete(f"/api/v2/templates/{tid}").status_code == 204
    assert api.get(f"/api/v2/templates/{tid}").json()["code"] == "template_not_found"


# ---- LLMs (D7) and A-045 -----------------------------------------------------------------

def test_llm_crud_masks_keys(api):
    r = api.post("/api/v2/llms", json={"id": "mine", "name": "Mine", "APIstyle": "openai",
                                       "APIkey": "sk-secret-123456", "APIurl": "https://api.example.com/v1",
                                       "model": "m"})
    assert r.status_code == 201
    listed = next(l for l in api.get("/api/v2/llms").json()["items"] if l["id"] == "mine")
    assert "sk-secret-123456" not in str(listed)
    assert api.post("/api/v2/llms", json={"id": "mine", "name": "Again", "APIstyle": "openai"}).json()["code"] == "id_taken"
    assert api.patch("/api/v2/llms/mine", json={"name": "Renamed"}).json()["name"] == "Renamed"
    assert api.delete("/api/v2/llms/mine").status_code == 204
    assert api.get("/api/v2/llms/mine").json()["code"] == "llm_not_found"


def test_llm_selection(api):
    assert api.put("/api/v2/llm-selection", json={"llm_id": "nope"}).status_code in (404, 422)
    assert api.put("/api/v2/llm-selection", json={"llm_id": "default"}).status_code == 200
    assert api.get("/api/v2/llm-selection").json()["llm_id"] == "default"


class _Agent:
    def __init__(self, outcome):
        self.outcome = outcome

    async def run(self, prompt):
        if isinstance(self.outcome, BaseException):
            raise self.outcome

        class R:
            output = self.outcome
        return R()


def _fake_llm(monkeypatch, outcome, seen=None):
    import llm

    class Fake:
        def __init__(self, llm_id, config=None, **k):
            if seen is not None:
                seen.append(dict(config or {}))
            self.llm_agent = _Agent(outcome)
    monkeypatch.setattr(llm, "LLM", Fake)


def test_llm_test_ok_and_saves_nothing(api, monkeypatch):
    seen = []
    _fake_llm(monkeypatch, "OK", seen)
    before = api.get("/api/v2/llms/default").json()
    r = api.post("/api/v2/llms/default:test", json={"model": "other-model"})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["model"] == "other-model"
    assert seen[0]["model"] == "other-model"
    assert api.get("/api/v2/llms/default").json() == before


class _ProviderError(Exception):
    def __init__(self, status):
        super().__init__("boom")
        self.status_code = status


@pytest.mark.parametrize("error,code", [(ConnectionError("refused"), "llm_unreachable"),
                                        (_ProviderError(401), "llm_rejected"),
                                        (_ProviderError(500), "llm_error")])
def test_llm_test_failures(api, monkeypatch, error, code):
    _fake_llm(monkeypatch, error)
    r = api.post("/api/v2/llms/default:test")
    assert r.status_code == 502 and r.json()["code"] == code


def test_llm_test_unknown_is_404(api):
    assert api.post("/api/v2/llms/nope:test").json()["code"] == "llm_not_found"


# ---- the old settings routes are gone (A-016) --------------------------------------------

@pytest.mark.parametrize("method,path", [
    ("get", "/api/channels"), ("get", "/api/llms"), ("get", "/api/prompts"),
    ("get", "/api/get-channels/"), ("get", "/api/get-llms/"), ("get", "/api/llm-selection"),
    ("get", "/api/llm-providers"), ("get", "/api/open-llm/default"),
    ("get", "/api/open-brainstorm-agent/default")])
def test_old_settings_routes_are_gone(api, method, path):
    assert getattr(api, method)(path).status_code in (404, 405)
