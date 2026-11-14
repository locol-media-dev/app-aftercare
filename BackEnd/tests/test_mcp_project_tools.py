"""CORE-38: one-row project creation, the Generated Story pre-fill, and the project tools."""

import json

import pytest
from fastapi.testclient import TestClient

import db_manager
import main
from business_models import SaveBusinessSurveyRequest
from business_survey import save_business_survey_data
from buttons_handler import get_projects, persist_projects
from models import DropDownItem
from persist_data import get_project_data
from story_ideas import save_story_idea
from voice_manager import SaveVoiceRequest, save_voice


def _as(mcp):
    return db_manager.user_context(mcp.user_id)


@pytest.fixture
def story(mcp):
    with _as(mcp):
        save_business_survey_data(SaveBusinessSurveyRequest(
            survey_data={"business_name": "Hill Bakery", "target_audience": "Neighbours"},
            timestamp="2026-11-01T10:00:00"))
        save_story_idea("s1", {"id": "s1", "title": "Why I bake", "story_angle": "From a kitchen",
                               "why_relevant": "Neighbours care"})
    return mcp


def test_add_project_touches_no_other_row(user_db):
    from project_creation import add_project
    persist_projects([DropDownItem(id="old", name="Old")])
    add_project("new", "New")
    assert {p["id"] for p in get_projects()} == {"old", "new"}


def test_a_stale_list_save_is_last_writer_wins(user_db):
    """Documents why Web now creates with POST /api/projects: the old path drops rows."""
    from project_creation import add_project
    stale = [DropDownItem(id="old", name="Old")]
    persist_projects(stale)
    add_project("from-assistant", "Assistant's project")
    persist_projects(stale)  # a tab that loaded the list earlier, renaming something
    assert {p["id"] for p in get_projects()} == {"old"}


def test_story_project_is_prefilled_like_the_web_app(story):
    created = story.call("create_project", story_idea_id="s1")
    assert created["name"] == "Why I bake" and created["prefilled"] is True
    with _as(story):
        data = get_project_data(created["project_id"])
    assert data["question_set"] == "Generated Story"
    q1, q2 = data["survey_data"]["q1"]["value"], data["survey_data"]["q2"]["value"]
    assert q1 == "What is your business name?: Hill Bakery\n\nWho is your target audience?: Neighbours"
    assert q2 == "From a kitchen\n\nNeighbours care"


def test_rest_route_and_tool_agree(story, jwt_keys):
    from jwt_utils import create_jwt_token
    http = TestClient(main.app)
    response = http.post("/api/projects", json={"question_set": "Generated Story", "story_idea_id": "s1"},
                         headers={"Authorization": f"Bearer {create_jwt_token(story.user_id)}"})
    assert response.status_code == 200
    via_tool = story.call("create_project", story_idea_id="s1")
    assert via_tool["note"].startswith("You already had a project with this name")
    with _as(story):
        surveys = [get_project_data(pid)["survey_data"] for pid in (response.json()["id"], via_tool["project_id"])]
    assert surveys[0] == surveys[1]


def test_create_refuses_unknowns(story):
    assert "No question set called 'Nope'" in story.call_error("create_project", question_set="Nope", name="x")
    assert "No story idea with that id." in story.call_error("create_project", story_idea_id="nope")
    assert "name of 1 to 120" in story.call_error("create_project", question_set="Tell your story", name="")


def test_question_sets_are_listed_with_purpose(mcp):
    sets = {s["name"]: s["description"] for s in mcp.call("list_question_sets")["items"]}
    assert set(sets) == {"Generated Story", "Tell your story", "Default Question Set"}
    assert all(sets.values())


def test_survey_answers_merge_in_webs_shape(mcp):
    project = mcp.call("create_project", question_set="Tell your story", name="Origins")
    pid = project["project_id"]
    mcp.call("save_project_survey_answers", project_id=pid, answers={"q1": "In my kitchen"})
    result = mcp.call("save_project_survey_answers", project_id=pid,
                      answers={"q2": "Neighbours", "q8": ["blog", "LINKEDIN"]})
    with _as(mcp):
        stored = get_project_data(pid)["survey_data"]
    assert stored["q1"] == {"value": "In my kitchen"}
    assert stored["q8"] == {"value": ["Blog", "LinkedIn"]}  # canonical channel names
    assert result["saved"] == ["q2", "q8"]
    questions = mcp.call("get_project_survey_questions", project_id=pid)
    q8 = next(q for p in questions["pages"] for q in p["questions"] if q["question_id"] == "q8")
    assert q8["type"] == "channels" and q8["answer"] == ["Blog", "LinkedIn"]


def test_survey_answers_are_validated(mcp):
    pid = mcp.call("create_project", question_set="Tell your story", name="Origins")["project_id"]
    error = mcp.call_error("save_project_survey_answers", project_id=pid,
                           answers={"q1": "ok", "q8": ["Carrier pigeon"], "zz": "x"})
    assert "Nothing was saved" in error and "q8" in error and "zz" in error
    with _as(mcp):
        assert get_project_data(pid)["survey_data"] == {}


def test_project_voice(mcp):
    pid = mcp.call("create_project", question_set="Tell your story", name="Origins")["project_id"]
    with _as(mcp):
        voice_id = save_voice(SaveVoiceRequest(name="Plain", voice_prompt="Plainly."))["id"]
    assert mcp.call("set_project_voice", project_id=pid, voice_id=voice_id)["voice"] == "Plain"
    assert mcp.call("get_project", project_id=pid)["voice"]["name"] == "Plain"
    assert mcp.call("set_project_voice", project_id=pid, voice_id=None)["voice"] is None
    assert "No voice with that id." in mcp.call_error("set_project_voice", project_id=pid, voice_id="nope")
