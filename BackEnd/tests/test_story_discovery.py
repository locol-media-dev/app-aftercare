"""Step 5, D1 story discovery: the business profile and story ideas behind /api/v2
(04a §2.1, §5).

Each test names the requirement or flaw it holds in place (04b, 04c F-/A- ids).
"""
import json

import pytest
from fastapi.testclient import TestClient

import brainstorm_agent
import db_manager
import main
import story_creation_agent
from domains.story_discovery import public as story_discovery
from drafting_helpers import save_profile

COMPLETE = {
    "business_name": "Hill Bakery",
    "business_description": "Sourdough and pastries",
    "industry": "Food & Beverage",
    "target_audience": "Neighbours and cafes",
    "business_goals": ["Brand Awareness"],
}


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def api(registered_user, jwt_keys):
    from jwt_utils import create_jwt_token
    user_id = registered_user()
    http = TestClient(main.app)
    http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
    http.user_id = user_id
    return http


def _pv(api):
    """If-Match with the profile's current version: a PATCH needs it (A-006)."""
    return {"If-Match": f'"{api.get('/api/v2/profile').json()['version']}"'}


@pytest.fixture
def fake_stories(monkeypatch):
    state = {"raw": None, "prompts": [], "titles": ["Why I bake", "The oven fire"]}

    class Agent:
        async def invoke(self, prompt):
            state["prompts"].append(prompt)

            class R:
                output = state["raw"] or json.dumps({"story_ideas": [
                    {"title": t, "story_angle": "a", "why_relevant": "b", "post_topics": ["x"],
                     "source": "skill", "target_emotion": "Inspire"} for t in state["titles"]]})
            return R()

    monkeypatch.setattr(story_creation_agent, "story_creation_agent_create", lambda llm: Agent())
    return state


def _profile(api):
    return api.get("/api/v2/profile")


# ---- the profile ----------------------------------------------------------------------

def test_a_new_profile_is_empty_at_version_0(api):
    r = _profile(api)
    assert r.status_code == 200 and r.headers["ETag"] == '"0"'
    body = r.json()
    assert body["answers"] == {} and body["version"] == 0
    assert body["completeness"]["complete"] is False


def test_patch_merges_answers_and_bumps_the_version(api):
    """BIZ-FR-002: only the answers sent change."""
    r = api.patch("/api/v2/profile", json={"answers": {"business_name": "Hill Bakery"}}, headers=_pv(api))
    assert r.status_code == 200 and r.json()["version"] == 1
    r = api.patch("/api/v2/profile", json={"answers": {"industry": "Food & Beverage"}}, headers=_pv(api))
    assert r.json()["answers"] == {"business_name": "Hill Bakery", "industry": "Food & Beverage"}
    assert r.headers["ETag"] == '"2"'


def test_unknown_question_is_refused_and_nothing_saved(api):
    """F-06 (L-17, API-GAP-06)."""
    r = api.patch("/api/v2/profile", json={"answers": {"business_name": "x", "no_such_question": "y"}}, headers=_pv(api))
    assert r.status_code == 422 and r.json()["code"] == "invalid_answers"
    assert "no_such_question" in r.json()["detail"]["message"]
    assert _profile(api).json()["answers"] == {}


def test_wrong_kinds_of_answer_are_refused(api):
    r = api.patch("/api/v2/profile", json={"answers": {"industry": "Not an option",
                                                        "business_goals": "Brand Awareness"}}, headers=_pv(api))
    assert r.status_code == 422 and len(r.json()["detail"]["problems"]) == 2


def test_a_stale_save_is_refused(api):
    """F-07 (BIZ-FR-003, API-GAP-04)."""
    version = _profile(api).json()["version"]
    assert api.patch("/api/v2/profile", json={"answers": {"business_name": "Client 2"}},
                     headers={"If-Match": f'"{version}"'}).status_code == 200
    r = api.patch("/api/v2/profile", json={"answers": {"business_name": "Client 1"}},
                  headers={"If-Match": f'"{version}"'})
    assert r.status_code == 412 and r.json()["detail"]["current_version"] == version + 1
    assert _profile(api).json()["answers"]["business_name"] == "Client 2"


def test_null_blank_and_placeholder_clear_an_answer(api):
    api.patch("/api/v2/profile", json={"answers": COMPLETE}, headers=_pv(api))
    r = api.patch("/api/v2/profile", json={"answers": {"business_name": None, "business_description": "  ",
                                                        "industry": "Select Industry"}}, headers=_pv(api))
    assert r.status_code == 200
    answers = r.json()["answers"]
    assert not {"business_name", "business_description", "industry"} & set(answers)


def test_extra_body_fields_are_refused(api):
    assert api.patch("/api/v2/profile", json={"answers": {}, "survey_data": {}}, headers=_pv(api)).status_code == 422


def test_completeness_follows_the_required_questions(api):
    """BR-BIZ-03."""
    r = api.patch("/api/v2/profile", json={"answers": COMPLETE}, headers=_pv(api))
    assert r.json()["completeness"]["complete"] is True
    r = api.patch("/api/v2/profile", json={"answers": {"target_audience": None}}, headers=_pv(api))
    missing = r.json()["completeness"]["required_unanswered"]
    assert r.json()["completeness"]["complete"] is False and missing


def test_questionnaire_lists_pages_with_answers(api):
    api.patch("/api/v2/profile", json={"answers": {"business_name": "Hill Bakery"}}, headers=_pv(api))
    body = api.get("/api/v2/questionnaires/business").json()
    assert len(body["pages"]) == 4
    first = {q["question_id"]: q["answer"] for q in body["pages"][0]["questions"]}
    assert first["business_name"] == "Hill Bakery"


def test_profile_summary_labels_every_answer(user_db):
    """L-05: every answered question, labelled by the questionnaire, no hard-coded ids."""
    save_profile({**COMPLETE, "hobby_communities": "Bread forum"})
    text = story_discovery.profile_summary_text()
    for value in ("Hill Bakery", "Sourdough and pastries", "Food & Beverage", "Brand Awareness",
                  "Bread forum"):
        assert value in text
    assert "business_name" not in text


# ---- stories --------------------------------------------------------------------------

def test_stories_need_a_complete_profile(api, fake_stories):
    """F-14 (BR-BIZ-03): 422 profile_incomplete, and no AI call."""
    api.patch("/api/v2/profile", json={"answers": {"business_name": "Only one answer"}}, headers=_pv(api))
    r = api.post("/api/v2/stories:generate", json={"confirm_replace": True})
    assert r.status_code == 422 and r.json()["code"] == "profile_incomplete"
    assert not fake_stories["prompts"]


def test_generate_reads_the_stored_profile_and_replaces_only_with_confirm(api, fake_stories):
    """F-14 (BR-STORY-04), L-04: the prompt is the stored profile; a set is replaced only on confirm."""
    api.patch("/api/v2/profile", json={"answers": {**COMPLETE, "hobby_communities": "Bread forum"}}, headers=_pv(api))
    r = api.post("/api/v2/stories:generate", json={})
    assert r.status_code == 200 and [s["title"] for s in r.json()["items"]] == ["Why I bake", "The oven fire"]
    assert "Bread forum" in fake_stories["prompts"][-1]
    before = [s["id"] for s in api.get("/api/v2/stories").json()["items"]]

    r = api.post("/api/v2/stories:generate", json={"confirm_replace": False})
    assert r.status_code == 409 and r.json()["code"] == "confirm_required"
    assert [s["id"] for s in api.get("/api/v2/stories").json()["items"]] == before

    fake_stories["titles"] = ["A new one"]
    r = api.post("/api/v2/stories:generate", json={"confirm_replace": True})
    assert [s["title"] for s in r.json()["items"]] == ["A new one"]
    story = r.json()["items"][0]
    assert api.get(f"/api/v2/stories/{story['id']}").json()["story_angle"] == "a"


def test_an_unreadable_reply_changes_nothing(api, fake_stories):
    api.patch("/api/v2/profile", json={"answers": COMPLETE}, headers=_pv(api))
    api.post("/api/v2/stories:generate", json={})
    fake_stories["raw"] = "not json"
    r = api.post("/api/v2/stories:generate", json={"confirm_replace": True})
    assert r.status_code == 422 and r.json()["code"] == "unreadable_reply"
    assert len(api.get("/api/v2/stories").json()["items"]) == 2


def test_story_generation_refuses_client_survey_data(api, fake_stories):
    """A-015, L-04: the AI route takes no survey from the client."""
    r = api.post("/api/v2/stories:generate", json={"confirm_replace": True, "business_survey": {}})
    assert r.status_code == 422
    assert not fake_stories["prompts"]


def test_unknown_story_is_404(api):
    r = api.get("/api/v2/stories/nope")
    assert r.status_code == 404 and r.json()["code"] == "story_not_found"


def test_old_routes_are_gone(api):
    for method, path in [("get", "/api/get-business-survey"), ("post", "/api/save-business-survey"),
                         ("post", "/api/invoke-story-creation-llm"), ("get", "/api/get-story-ideas"),
                         ("get", "/api/open-story-creation-agent/default")]:
        assert getattr(api, method)(path).status_code in (404, 405), path


# ---- the profile in other domains' prompts ----------------------------------------------

def test_every_business_answer_reaches_the_idea_prompt(api, monkeypatch):
    """F-05 (STORY-FR-004, L-05): the post-idea prompt carries every answered business question."""
    prompts = []

    class Agent:
        async def invoke(self, prompt):
            prompts.append(prompt)

            class R:
                output = json.dumps({"brainstorm_ideas": [
                    {"title": "Intro", "description": "d", "content_type": "story", "platform": "Blog",
                     "goal": "g"}]})
            return R()

    monkeypatch.setattr(brainstorm_agent, "brainstorm_agent_create", lambda llm: Agent())
    answers = {**COMPLETE, "unique_approach": "UNIQUETOKEN", "hobby_communities": "HOBBYTOKEN"}
    api.patch("/api/v2/profile", json={"answers": answers}, headers=_pv(api))
    pid = api.post("/api/v2/projects", json={"name": "P", "question_set": "Tell your story"}).json()["id"]
    assert api.post(f"/api/v2/projects/{pid}/ideas:generate", json={}).status_code == 200
    for value in ("Hill Bakery", "Sourdough and pastries", "UNIQUETOKEN", "HOBBYTOKEN"):
        assert value in prompts[-1], value


def test_a_story_project_is_prefilled_from_the_profile(api, fake_stories):
    """CORE-38: the Generated Story survey's q1 is the profile summary, q2 the story."""
    api.patch("/api/v2/profile", json={"answers": COMPLETE}, headers=_pv(api))
    story = api.post("/api/v2/stories:generate", json={}).json()["items"][0]
    r = api.post("/api/v2/projects", json={"question_set": "Generated Story", "story_idea_id": story["id"]})
    assert r.status_code == 201 and r.json()["prefilled"] is True and r.json()["name"] == "Why I bake"
    with db_manager.user_context(api.user_id):
        from domains.campaigns.public import project_survey as get_project_data
        survey = get_project_data(r.json()["id"])["survey_data"]
    assert "Hill Bakery" in survey["q1"]["value"] and survey["q2"]["value"] == "a\n\nb"
