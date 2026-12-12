"""Step 3, D3 drafting: one store of draft versions behind /api/v2 (04a §2.3, §5).

Each test names the requirement or flaw it holds in place (04b, 04c F-/A- ids).
"""
import pytest
from fastapi.testclient import TestClient

import db_manager
import main
from drafting_helpers import fake_agent, idea, seed_project


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def api(registered_user, jwt_keys, monkeypatch):
    """Alice, signed in, with project p1 holding ideas a (Reddit) and b (LinkedIn)."""
    from jwt_utils import create_jwt_token
    seen = []
    fake_agent(monkeypatch, reply=lambda text: (
        "<p>Revised <script>alert(1)</script><b>text</b></p>" if "REVISE" in text
        else "<p>Draft <img src=x onerror=alert(1)><a href='javascript:x'>link</a></p>"),
        seen=seen)
    user_id = registered_user()
    with db_manager.user_context(user_id):
        seed_project("p1", [idea("a", "Reddit", "First"), idea("b", "LinkedIn", "Second")])
    http = TestClient(main.app)
    http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
    http.user_id = user_id
    http.seen = seen
    return http


BASE = "/api/v2/projects/p1"


def _save(api, idea_id, html, base=None):
    return api.post(f"{BASE}/ideas/{idea_id}/drafts", json={"html": html, "base_version_id": base})


def test_generate_drafts_ideas_by_id_and_stores_versions(api):
    """DRAFT-FR-001/003: ideas by id; context from saved data, never the client's copy."""
    r = api.post(f"{BASE}/drafts:generate", json={"idea_ids": ["a", "b"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["drafted"] == 2 and body["failed"] == 0
    first = body["results"][0]["version"]
    assert first["origin"] == "generated" and first["idea_id"] == "a"
    current = api.get(f"{BASE}/ideas/a/draft").json()
    assert current["id"] == first["id"]


def test_generate_refuses_client_context_and_unknown_ideas(api):
    """F-09 (drafts part): the old body with survey copies is refused; unknown ids are 404."""
    forged = api.post(f"{BASE}/drafts:generate",
                      json={"idea_ids": ["a"], "business_survey": {"name": "FORGED"}})
    assert forged.status_code == 422
    assert api.post(f"{BASE}/drafts:generate", json={"idea_ids": ["nope"]}).status_code == 404
    assert api.post("/api/v2/projects/nope/drafts:generate",
                    json={"idea_ids": ["a"]}).status_code == 404


def test_more_than_25_ideas_is_refused_before_any_ai_call(api):
    """A-022."""
    r = api.post(f"{BASE}/drafts:generate", json={"idea_ids": [f"i{n}" for n in range(26)]})
    assert r.status_code == 422 and not api.seen


def test_model_html_is_restricted_when_stored(api):
    """BR-DRAFT-02, F-23: nothing beyond the allowed tags is stored or returned."""
    api.post(f"{BASE}/drafts:generate", json={"idea_ids": ["a"]})
    html = api.get(f"{BASE}/ideas/a/draft").json()["html"]
    assert "<img" not in html and "onerror" not in html and "javascript:" not in html
    assert "Draft" in html


def test_one_current_draft_whatever_the_channel(api):
    """F-10, L-06: the newest version is current even after the idea moved channel."""
    v1 = _save(api, "a", "<p>One</p>").json()
    with db_manager.user_context(api.user_id):
        from drafting_helpers import insert_version
        insert_version("p1", "a", "9999-01-01T00:00:00+00:00", "<p>Two on another channel</p>")
    current = api.get(f"{BASE}/ideas/a/draft").json()
    assert "Two" in current["html"] and current["id"] != v1["id"]
    card = api.get("/api/get-project-brainstorming-ideas", params={"project_id": "p1"}).json()
    ideas = card["data"]["brainstorm_ideas"] if isinstance(card, dict) and "data" in card else card
    shown = next(i for i in ideas if i.get("id") == "a")
    assert "Two" in (shown.get("generated_content") or str(shown))


def test_a_stale_editor_save_is_refused(api):
    """F-11, DRAFT-FR-007: two tabs from one base; the second save is a 409."""
    base = _save(api, "a", "<p>Base</p>").json()["id"]
    assert _save(api, "a", "<p>Tab 1</p>", base).status_code == 201
    r = _save(api, "a", "<p>Tab 2</p>", base)
    assert r.status_code == 409
    assert r.json()["code"] == "stale_version" and r.json()["detail"]["current_version_id"]


def test_first_save_needs_no_base_but_a_later_one_does(api):
    assert _save(api, "a", "<p>First</p>").status_code == 201
    assert _save(api, "a", "<p>No base</p>").status_code == 409


def test_drafts_only_for_ideas_that_exist(api):
    """A-032, BR-DRAFT-01."""
    r = _save(api, "ghost", "<p>orphan</p>")
    assert r.status_code == 404 and r.json()["code"] == "idea_not_found"
    assert api.get(f"{BASE}/ideas/ghost/draft").status_code == 404


def test_no_draft_yet_is_its_own_404(api):
    r = api.get(f"{BASE}/ideas/b/draft")
    assert r.status_code == 404 and r.json()["code"] == "no_draft"


def test_history_is_a_get_with_typed_origins_and_no_prompt(api):
    """A-030, A-031, DRAFT-FR-012."""
    base = _save(api, "a", "<p>Mine</p>").json()["id"]
    api.post(f"{BASE}/ideas/a/drafts:revise", json={"instruction": "REVISE shorter",
                                                    "base_version_id": base})
    page = api.get(f"{BASE}/ideas/a/drafts").json()
    assert [v["origin"] for v in page["items"]] == ["revised", "manual"]
    assert all("instruction" not in v and "query" not in v for v in page["items"])


def test_history_pages(api):
    base = None
    for n in range(5):
        base = _save(api, "a", f"<p>v{n}</p>", base).json()["id"]
    first = api.get(f"{BASE}/ideas/a/drafts", params={"limit": 2}).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    rest = api.get(f"{BASE}/ideas/a/drafts", params={"limit": 10, "cursor": first["next_cursor"]}).json()
    assert len(rest["items"]) == 3 and rest["next_cursor"] is None
    ids = [v["id"] for v in first["items"] + rest["items"]]
    assert len(set(ids)) == 5


def test_revise_applies_the_project_voice(api):
    """F-13, DRAFT-FR-008: the editor sends no voice; the project's is used anyway."""
    from voice_manager import SaveVoiceRequest, SetProjectVoiceRequest, save_voice, set_project_voice
    with db_manager.user_context(api.user_id):
        voice = save_voice(SaveVoiceRequest(name="Warm", voice_prompt="BMVOICE warm and short"))
        set_project_voice("p1", SetProjectVoiceRequest(voice_id=voice["id"]))
    base = _save(api, "a", "<p>Start</p>").json()["id"]
    r = api.post(f"{BASE}/ideas/a/drafts:revise", json={"instruction": "REVISE it",
                                                        "base_version_id": base})
    assert r.status_code == 200, r.text
    assert r.json()["voice_id"] == voice["id"]
    assert api.seen[-1][1] and "BMVOICE" in api.seen[-1][1]
    assert "<script" not in r.json()["html"]


def test_revise_from_an_old_version_is_refused(api):
    base = _save(api, "a", "<p>Start</p>").json()["id"]
    _save(api, "a", "<p>Newer</p>", base)
    r = api.post(f"{BASE}/ideas/a/drafts:revise", json={"instruction": "REVISE", "base_version_id": base})
    assert r.status_code == 409 and not any("REVISE" in s[2] for s in api.seen)


def test_unknown_fields_are_refused(api):
    """A-015."""
    r = api.post(f"{BASE}/ideas/a/drafts:revise",
                 json={"instruction": "x", "panel_fractions": "[1,1]"})
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"


def test_old_routes_are_gone(api):
    for method, path in (("post", "/api/llm-invoke/"), ("post", "/api/persist-content/"),
                         ("post", "/api/get-history/"), ("get", "/api/check-item-llm-channel/a"),
                         ("post", "/api/generate-project-items")):
        r = api.post(path, json={}) if method == "post" else api.get(path)
        assert r.status_code in (404, 405), path


def test_another_users_drafts_dont_exist(api, registered_user):
    from jwt_utils import create_jwt_token
    _save(api, "a", "<p>Alice's</p>")
    bob = TestClient(main.app)
    bob.headers.update({"Authorization": f"Bearer {create_jwt_token(registered_user('bob'))}"})
    assert bob.get(f"{BASE}/ideas/a/draft").status_code == 404
    assert bob.post(f"{BASE}/ideas/a/drafts", json={"html": "<p>x</p>"}).status_code == 404


def test_restrict_html_keeps_the_allowed_set():
    from domains.drafting.model import restrict_html
    out = restrict_html('<h2 class="x">T</h2><p style="c">a <a href="https://e.com" onclick="x">l</a>'
                        '<span>s</span></p><style>p{}</style><ul><li>i</li></ul>')
    assert out == '<h2>T</h2><p>a <a href="https://e.com">l</a>s</p><ul><li>i</li></ul>'
