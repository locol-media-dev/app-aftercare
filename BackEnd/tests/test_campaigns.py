"""Step 4, D2 campaigns: projects, post ideas, stars, snippets and the working list
behind /api/v2 (04a §2.2, §5).

Each test names the requirement or flaw it holds in place (04b, 04c F-/A- ids).
"""
import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import brainstorm_agent
import db_manager
import main
from domains.campaigns import public as campaigns
from drafting_helpers import idea, insert_version, seed_project


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def api(registered_user, jwt_keys):
    """Alice, signed in, with project p1 holding ideas a (Reddit) and b (LinkedIn)."""
    from jwt_utils import create_jwt_token
    user_id = registered_user()
    with db_manager.user_context(user_id):
        seed_project("p1", [idea("a", "Reddit", "First"), idea("b", "LinkedIn", "Second")],
                     name="Bakery")
    http = TestClient(main.app)
    http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
    http.user_id = user_id
    return http


@pytest.fixture
def fake_ideas(monkeypatch):
    """The brainstorm agent, answering with `state["ideas"]` (or `state["raw"]`)."""
    state = {"ideas": [
        {"title": "Intro", "description": "d", "content_type": "story", "platform": "reddit", "goal": "g"},
        {"title": "Second", "description": "d", "content_type": "story", "platform": "LinkedIn", "goal": "g"},
        {"title": "Third", "description": "d", "content_type": "story", "platform": "Reddit", "goal": "g"},
    ], "raw": None, "calls": 0}

    class Agent:
        async def invoke(self, prompt):
            state["calls"] += 1

            class R:
                output = state["raw"] or json.dumps({"brainstorm_ideas": state["ideas"]})
            return R()

    monkeypatch.setattr(brainstorm_agent, "brainstorm_agent_create", lambda llm: Agent())
    return state


def _ids(api, pid="p1"):
    return [i["id"] for i in api.get(f"/api/v2/projects/{pid}/ideas").json()["items"]]


def _version(api, pid="p1"):
    return api.get(f"/api/v2/projects/{pid}/ideas").json()["version"]


def _im(api, pid="p1"):
    """If-Match with the list's current version: idea writes need it (A-006)."""
    return {"If-Match": f'"{_version(api, pid)}"'}


NEW_IDEA = {"title": "New", "description": "d", "content_type": "story", "platform": "Reddit", "goal": "g"}


# ---- projects ---------------------------------------------------------------------------

def test_create_get_and_list_projects(api):
    """CAMP-FR-001, T-CAMP-001: create one project; read it back with its fixed set."""
    r = api.post("/api/v2/projects", json={"name": "Origins", "question_set": "Tell your story"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    got = api.get(f"/api/v2/projects/{pid}").json()
    assert got["name"] == "Origins" and got["question_set"] == "Tell your story"
    assert got["stage"] in ("created", "survey_complete") and got["idea_count"] == 0
    names = [p["name"] for p in api.get("/api/v2/projects").json()["items"]]
    assert names == ["Bakery", "Origins"]


def test_project_name_length_is_checked(api):
    """A-010, BR-CAMP-01: names are 1-120 characters."""
    for name in ("", "   ", "x" * 121):
        r = api.post("/api/v2/projects", json={"name": name, "question_set": "Tell your story"})
        assert r.status_code == 422, (name, r.text)
        assert r.json()["code"] == "invalid_name"


def test_unknown_project_is_a_problem_json_404(api):
    """A-003, A-004: unknown ids are 404 problem+json with a code, on read and write."""
    for method, path in (("get", "/api/v2/projects/nope"), ("get", "/api/v2/projects/nope/ideas"),
                         ("delete", "/api/v2/projects/nope"), ("post", "/api/v2/projects/nope:archive")):
        r = getattr(api, method)(path)
        assert r.status_code == 404, (path, r.text)
        assert r.headers["content-type"].startswith("application/problem+json")
        assert r.json()["code"] == "project_not_found"


def test_rename_archive_restore(api):
    """CAMP-FR-005/006: rename, archive and restore one project, touching no other."""
    other = api.post("/api/v2/projects", json={"name": "Other", "question_set": "Tell your story"}).json()
    assert api.patch("/api/v2/projects/p1", json={"name": "Renamed"}).json()["name"] == "Renamed"
    assert api.patch("/api/v2/projects/p1", json={"name": ""}).status_code == 422
    archived = api.post("/api/v2/projects/p1:archive").json()
    assert archived["archived_at"]
    active = [p["id"] for p in api.get("/api/v2/projects").json()["items"]]
    assert active == [other["id"]]
    assert [p["id"] for p in api.get("/api/v2/projects?archived=true").json()["items"]] == ["p1"]
    assert api.post("/api/v2/projects/p1:restore").json()["archived_at"] is None
    assert len(api.get("/api/v2/projects").json()["items"]) == 2


def test_patch_sets_and_clears_the_voice(api):
    voice = api.post("/api/v2/voices", json={"name": "Warm", "prompt": "Write warmly."}).json()
    voice_id = voice.get("id") or voice.get("voice_id")
    assert api.patch("/api/v2/projects/p1", json={"voice_id": voice_id}).json()["voice_id"] == voice_id
    assert api.patch("/api/v2/projects/p1", json={"voice_id": None}).json()["voice_id"] is None
    assert api.patch("/api/v2/projects/p1", json={"voice_id": "nope"}).status_code == 404


def test_delete_project_cascades(api):
    """CAMP-FR-007: a deleted project leaves no ideas, stars, snippets or drafts behind."""
    api.put("/api/v2/projects/p1/ideas/a/star", json={"starred": True})
    with db_manager.user_context(api.user_id):
        insert_version("p1", "a", "2026-11-01T10:00:00")
    assert api.delete("/api/v2/projects/p1").status_code == 204
    assert api.get("/api/v2/projects/p1").status_code == 404
    with db_manager.user_context(api.user_id):
        conn = db_manager.get_db_connection()
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE project_id = 'p1'").fetchone()[0]
                  for t in ("post_ideas", "idea_stars", "idea_snippets", "draft_versions")}
        conn.close()
    assert not any(counts.values()), counts
    assert api.get("/api/v2/working-list").json()["starred"] == []


def test_replace_the_whole_project_list_is_gone(api):
    """F-19, retired E-007: no route rewrites the project list."""
    assert api.post("/api/persist-projects/", json={"dropdownList": []}).status_code == 404
    assert len(api.get("/api/v2/projects").json()["items"]) == 1


def test_survey_save_keeps_the_question_set(api):
    """F-08, BR-CAMP-02: saving answers can't change a project's question set."""
    pid = api.post("/api/v2/projects", json={"name": "Origins", "question_set": "Tell your story"}).json()["id"]
    # The set isn't part of the request any more: sending one is refused, not ignored.
    r = api.patch(f"/api/v2/projects/{pid}/survey", json={"survey_data": {"q1": {"value": "x"}},
                                                          "question_set": "Default Question Set"})
    assert r.status_code == 422
    r = api.patch(f"/api/v2/projects/{pid}/survey", json={"survey_data": {"q1": {"value": "x"}}})
    assert r.status_code == 200 and r.json()["saved"]
    got = api.get(f"/api/v2/projects/{pid}").json()
    assert got["question_set"] == "Tell your story"
    assert got["survey_data"] == {"q1": {"value": "x"}}
    assert api.patch("/api/v2/projects/nope/survey", json={"survey_data": {}}).status_code == 404
    assert api.post("/api/save-project", json={"project_id": pid, "survey_data": {}}).status_code == 404


# ---- ideas --------------------------------------------------------------------------------

def test_ideas_list_in_order_with_roles_and_channel_names(api):
    """BR-IDEA-01: the first idea introduces the series."""
    body = api.get("/api/v2/projects/p1/ideas").json()
    assert [(i["id"], i["position"], i["role"], i["platform"]) for i in body["items"]] == [
        ("a", 1, "introduction", "Reddit"), ("b", 2, "post", "LinkedIn")]
    assert body["version"] and api.get("/api/v2/projects/p1/ideas").headers["etag"] == f'"{body["version"]}"'


def test_add_idea_at_a_position_and_with_a_chosen_id(api):
    """API-GAP-03: add one idea; renumbering keeps the introduction first."""
    r = api.post("/api/v2/projects/p1/ideas", json={**NEW_IDEA, "id": "manual-1", "position": 1}, headers=_im(api, "p1"))
    assert r.status_code == 201, r.text
    assert r.json()["idea"]["role"] == "introduction"
    assert _ids(api) == ["manual-1", "a", "b"]
    items = api.get("/api/v2/projects/p1/ideas").json()["items"]
    assert [i["role"] for i in items] == ["introduction", "post", "post"]
    again = api.post("/api/v2/projects/p1/ideas", json={**NEW_IDEA, "id": "manual-1"}, headers=_im(api, "p1"))
    assert again.status_code == 409 and again.json()["code"] == "idea_exists"


def test_idea_channel_must_be_a_project_channel(api):
    """F-14, BR-IDEA-02: an unknown channel is refused and nothing is stored."""
    r = api.post("/api/v2/projects/p1/ideas", json={**NEW_IDEA, "platform": "Not A Channel"}, headers=_im(api, "p1"))
    assert r.status_code == 422 and r.json()["code"] == "unknown_channel"
    assert _ids(api) == ["a", "b"]


def test_any_enabled_channel_may_be_used(api):
    """BR-IDEA-02 (as implemented): the survey's channel choice steers generation; an
    idea may still use any enabled channel, and moving one there works (F-10)."""
    pid = api.post("/api/v2/projects", json={"name": "Origins", "question_set": "Tell your story"}).json()["id"]
    api.patch(f"/api/v2/projects/{pid}/survey", json={"survey_data": {"q8": {"value": ["Blog"]}}})
    assert api.post(f"/api/v2/projects/{pid}/ideas", json={**NEW_IDEA, "platform": "Blog"}, headers=_im(api, pid)).status_code == 201
    added = api.post(f"/api/v2/projects/{pid}/ideas", json={**NEW_IDEA, "platform": "Reddit"}, headers=_im(api, pid))
    assert added.status_code == 201
    assert campaigns_channels(api, pid) == ["Blog"]
    channels = {c["name"]: c["id"] for c in api.get("/api/v2/channels").json()["items"]}
    api.patch(f"/api/v2/channels/{channels['X']}", json={"enabled": False})
    assert api.post(f"/api/v2/projects/{pid}/ideas", json={**NEW_IDEA, "platform": "X"}, headers=_im(api, pid)).status_code == 422


def campaigns_channels(api, pid):
    with db_manager.user_context(api.user_id):
        return [c["name"] for c in campaigns.project_channels(pid)]


def test_content_type_outside_the_channel_is_a_warning(api):
    """BR-IDEA-03: warning only."""
    r = api.post("/api/v2/projects/p1/ideas", json={**NEW_IDEA, "content_type": "carrier pigeon"}, headers=_im(api, "p1"))
    assert r.status_code == 201 and r.json()["warnings"]


def test_edit_one_idea_keeps_the_others(api):
    """T-IDEA-003: a PATCH changes one idea's fields only."""
    r = api.patch("/api/v2/projects/p1/ideas/a", json={"title": "Edited", "platform": "LinkedIn"}, headers=_im(api, "p1"))
    assert r.status_code == 200, r.text
    items = {i["id"]: i for i in api.get("/api/v2/projects/p1/ideas").json()["items"]}
    assert items["a"]["title"] == "Edited" and items["a"]["platform"] == "LinkedIn"
    assert items["b"]["title"] == "Second"
    assert api.patch("/api/v2/projects/p1/ideas/a", json={"title": ""}, headers=_im(api, "p1")).status_code == 422
    assert api.patch("/api/v2/projects/p1/ideas/nope", json={"title": "x"}, headers=_im(api, "p1")).status_code == 404


def test_stale_if_match_is_refused(api):
    """F-01, F-02, API-GAP-04: a write from an older copy of the list is a 412."""
    stale = _version(api)
    api.post("/api/v2/projects/p1/ideas", json=NEW_IDEA, headers=_im(api, "p1"))          # another client adds one
    r = api.patch("/api/v2/projects/p1/ideas/a", json={"title": "x"}, headers={"If-Match": f'"{stale}"'})
    assert r.status_code == 412 and r.json()["code"] == "version_mismatch"
    assert r.json()["detail"]["current_version"] == _version(api)
    fresh = api.patch("/api/v2/projects/p1/ideas/a", json={"title": "x"},
                      headers={"If-Match": _version(api)})
    assert fresh.status_code == 200
    assert fresh.headers["etag"] == f'"{fresh.json()["version"]}"'


def test_delete_idea_takes_its_star_and_snippets(api, monkeypatch):
    """F-12, BR-IDEA-05, BR-SNIP-01: no star or snippet outlives its idea."""
    import brainstorm_content_snippet

    async def reply(idea, prompt, voice_id=None):
        return "Some angles"
    monkeypatch.setattr(brainstorm_content_snippet, "brainstorm_on_idea", reply)
    api.put("/api/v2/projects/p1/ideas/a/star", json={"starred": True})
    assert api.post("/api/v2/projects/p1/ideas/a/snippets", json={"prompt": "Angles?"}).status_code == 201
    r = api.delete("/api/v2/projects/p1/ideas/a", headers=_im(api, "p1"))
    assert r.status_code == 200, r.text
    assert _ids(api) == ["b"]
    assert api.get("/api/v2/projects/p1/ideas").json()["items"][0]["role"] == "introduction"
    assert api.get("/api/v2/working-list").json()["starred"] == []
    with db_manager.user_context(api.user_id):
        conn = db_manager.get_db_connection()
        left = conn.execute("SELECT COUNT(*) FROM idea_snippets WHERE idea_id = 'a'").fetchone()[0]
        conn.close()
    assert left == 0
    assert api.delete("/api/v2/projects/p1/ideas/a", headers=_im(api, "p1")).status_code == 404


def test_idea_card_shows_the_current_draft(api):
    """F-10: the list carries the same current draft the editor opens."""
    with db_manager.user_context(api.user_id):
        insert_version("p1", "a", "2026-11-01T10:00:00", "<p>old</p>")
        newest = insert_version("p1", "a", "2026-11-02T10:00:00", "<p>new</p>")
    first = api.get("/api/v2/projects/p1/ideas").json()["items"][0]
    assert first["has_draft"] and first["generated_content"] == "<p>new</p>"
    assert first["draft_version_id"] == newest.id


# ---- generate ------------------------------------------------------------------------------

def test_generate_asks_before_replacing(api, fake_ideas):
    """A-014, CAMP-API-003: generating over existing ideas without confirmation is a 409."""
    r = api.post("/api/v2/projects/p1/ideas:generate", json={})
    assert r.status_code == 409 and r.json()["code"] == "confirm_required"
    assert fake_ideas["calls"] == 0 and _ids(api) == ["a", "b"]


def test_generate_replaces_with_confirm(api, fake_ideas):
    """F-03, IDEA-FR-002, BR-IDEA-04: the old ideas and their stars go; drafts stay."""
    api.put("/api/v2/projects/p1/ideas/a/star", json={"starred": True})
    with db_manager.user_context(api.user_id):
        insert_version("p1", "a", "2026-11-01T10:00:00")
    r = api.post("/api/v2/projects/p1/ideas:generate", json={"confirm_replace": True})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["title"] for i in items] == ["Intro", "Second", "Third"]
    assert [i["platform"] for i in items] == ["Reddit", "LinkedIn", "Reddit"]
    assert items[0]["role"] == "introduction" and all(i["origin"] == "generated" for i in items)
    assert not {"a", "b"} & set(_ids(api))
    assert api.get("/api/v2/working-list").json()["starred"] == []
    with db_manager.user_context(api.user_id):
        conn = db_manager.get_db_connection()
        kept = conn.execute("SELECT COUNT(*) FROM draft_versions WHERE idea_id = 'a'").fetchone()[0]
        conn.close()
    assert kept == 1                                        # the old draft is still in history


def test_generate_on_an_empty_project_needs_no_confirm(api, fake_ideas):
    pid = api.post("/api/v2/projects", json={"name": "New", "question_set": "Tell your story"}).json()["id"]
    assert api.post(f"/api/v2/projects/{pid}/ideas:generate", json={}).status_code == 200
    assert len(_ids(api, pid)) == 3


def test_unreadable_reply_changes_nothing(api, fake_ideas):
    fake_ideas["raw"] = "not json at all"
    r = api.post("/api/v2/projects/p1/ideas:generate", json={"confirm_replace": True})
    assert r.status_code == 422 and r.json()["code"] == "unreadable_reply"
    assert _ids(api) == ["a", "b"]


def test_generate_refuses_client_survey_copies(api, fake_ideas):
    """F-05/F-09: ids only - the server reads what it saved."""
    r = api.post("/api/v2/projects/p1/ideas:generate",
                 json={"confirm_replace": True, "business_survey": {"business_name": "FORGED"}})
    assert r.status_code == 422 and fake_ideas["calls"] == 0


# ---- stars and the working list ---------------------------------------------------------------

def test_star_and_unstar_is_idempotent(api):
    first = api.put("/api/v2/projects/p1/ideas/a/star", json={"starred": True}).json()
    again = api.put("/api/v2/projects/p1/ideas/a/star", json={"starred": True}).json()
    assert first["starred"] and first["starred_at"] == again["starred_at"]
    assert api.put("/api/v2/projects/p1/ideas/a/star", json={"starred": False}).json() == \
        {"starred": False, "starred_at": None}
    assert api.put("/api/v2/projects/p1/ideas/nope/star", json={"starred": True}).status_code == 404
    assert api.put("/api/v2/projects/nope/ideas/a/star", json={"starred": True}).status_code == 404


def test_working_list(api):
    """T-STAR-001, CORE-44: starred first, then recently drafted others; live ideas only."""
    with db_manager.user_context(api.user_id):
        campaigns.add_idea("p1", {**NEW_IDEA, "title": "c"}, idea_id="c")
        insert_version("p1", "a", "2026-11-01T10:00:00")
        insert_version("p1", "c", "2026-11-03T10:00:00")
        insert_version("p1", "ghost", "2026-11-05T10:00:00")
    api.put("/api/v2/projects/p1/ideas/b/star", json={"starred": True})
    body = api.get("/api/v2/working-list?recent=5").json()
    assert [i["idea_id"] for i in body["starred"]] == ["b"]
    assert [i["idea_id"] for i in body["recent"]] == ["c", "a"]
    entry = body["starred"][0]
    assert entry["project_name"] == "Bakery" and entry["platform"] == "LinkedIn"
    assert body["recent"][0]["has_draft"] is True


def test_recent_limit_is_not_clamped(api):
    """F-22, A-021, STAR-FR-002: recent outside 1-20 is a 422."""
    for n in (0, 21, 50):
        assert api.get(f"/api/v2/working-list?recent={n}").status_code == 422
    assert api.get("/api/v2/working-list?recent=20").status_code == 200


def test_recent_default_comes_from_the_environment(api, monkeypatch):
    with db_manager.user_context(api.user_id):
        for n, letter in enumerate("cdefgh"):
            campaigns.add_idea("p1", {**NEW_IDEA, "title": letter}, idea_id=letter)
            insert_version("p1", letter, f"2026-11-0{n + 1}T10:00:00")
    assert len(api.get("/api/v2/working-list").json()["recent"]) == 5
    monkeypatch.setenv("AFTERCARE_RECENT_ITEMS_LIMIT", "3")
    assert len(api.get("/api/v2/working-list").json()["recent"]) == 3


# ---- snippets -------------------------------------------------------------------------------

def test_brainstorm_reads_the_stored_idea(api, monkeypatch):
    """F-09 (snippet part), SNIP-FR-002: the idea is read from storage, not the client."""
    import brainstorm_content_snippet
    seen = []

    async def reply(idea, prompt, voice_id=None):
        seen.append((idea, prompt))
        return "Stub angles"
    monkeypatch.setattr(brainstorm_content_snippet, "brainstorm_on_idea", reply)
    forged = api.post("/api/v2/projects/p1/ideas/a/snippets",
                      json={"prompt": "Angles?", "description": "FORGED"})
    assert forged.status_code == 422
    r = api.post("/api/v2/projects/p1/ideas/a/snippets", json={"prompt": "Angles?"})
    assert r.status_code == 201, r.text
    assert seen[0][0]["title"] == "First" and seen[0][0]["platform"] == "Reddit"
    listed = api.get("/api/v2/projects/p1/ideas/a/snippets").json()["items"]
    assert [s["response"] for s in listed] == ["Stub angles"]
    assert api.get("/api/v2/projects/p1/ideas/nope/snippets").status_code == 404


# ---- tenancy, schema, the old routes ----------------------------------------------------------

def test_another_user_sees_none_of_it(api, registered_user):
    """A-002: B can't read or change A's projects or ideas by id."""
    from jwt_utils import create_jwt_token
    bob = TestClient(main.app)
    bob.headers.update({"Authorization": f"Bearer {create_jwt_token(registered_user('bob'))}"})
    assert bob.get("/api/v2/projects/p1").status_code == 404
    assert bob.get("/api/v2/projects/p1/ideas").status_code == 404
    assert bob.put("/api/v2/projects/p1/ideas/a/star", json={"starred": True}).status_code == 404
    assert bob.delete("/api/v2/projects/p1").status_code == 404
    assert len(_ids(api)) == 2


@pytest.mark.parametrize("method, path", [
    ("get", "/api/get-projects/"), ("post", "/api/persist-items/"), ("get", "/api/get-items/p1"),
    ("post", "/api/projects"), ("get", "/api/get-project?id=p1"),
    ("get", "/api/get-project-brainstorming-ideas?project_id=p1"),
    ("post", "/api/save-project-brainstorming-ideas"), ("post", "/api/invoke-brainstorm-llm"),
    ("post", "/api/brainstorm-idea"), ("get", "/api/brainstorm-content-snippets?idea_id=a"),
    ("put", "/api/projects/p1/ideas/a/star"), ("get", "/api/working-items"),
])
def test_old_routes_are_gone(api, method, path):
    """No compatibility shims (04a §5)."""
    kwargs = {"json": {}} if method in ("post", "put") else {}
    assert getattr(api, method)(path, **kwargs).status_code in (404, 405)


def test_channel_in_use_cannot_be_deleted(api):
    """F-15, BR-CHAN-02: ideas store the channel id, so deleting it is refused."""
    channels = {c["name"]: c["id"] for c in api.get("/api/v2/channels").json()["items"]}
    r = api.delete(f"/api/v2/channels/{channels['Reddit']}")
    assert r.status_code == 409 and r.json()["code"] == "in_use"
    assert api.delete(f"/api/v2/channels/{channels['Blog']}").status_code == 204


def test_renaming_a_channel_keeps_its_ideas(api):
    """F-15, Q7: ideas follow their channel through a rename."""
    channels = {c["name"]: c["id"] for c in api.get("/api/v2/channels").json()["items"]}
    assert api.patch(f"/api/v2/channels/{channels['Reddit']}", json={"name": "Reddit Renamed"}).status_code == 200
    assert api.get("/api/v2/projects/p1/ideas").json()["items"][0]["platform"] == "Reddit Renamed"


def test_service_errors_carry_codes(user_db):
    with pytest.raises(HTTPException) as err:
        campaigns.require_project("nope")
    assert err.value.status_code == 404 and err.value.detail["code"] == "project_not_found"
