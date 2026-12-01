"""CORE-36: read tools and resources, over the real MCP endpoint."""

import uuid

import pytest

import assistant_tokens
import db_manager
import item_stars
from business_models import SaveBusinessSurveyRequest
from business_survey import save_business_survey_data
from buttons_handler import persist_projects
from models import DropDownItem
from persist_data import save_project_data
from project_brainstorming_ideas import save_project_brainstorm_ideas
from voice_manager import SaveVoiceRequest, SetProjectVoiceRequest, save_voice, set_project_voice


def _history(project_id, item_id, when, html, fields="", query="q", prompt_id=None, llm="default"):
    conn = db_manager.get_db_connection()
    conn.execute(
        "INSERT INTO query_history (id, project_id, item_id, prompt_id, fields, llm, query, "
        "raw_output, query_datetime) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), project_id, item_id, prompt_id, fields, llm, query, html, when),
    )
    conn.commit()
    conn.close()


@pytest.fixture
def campaign(mcp):
    """One business survey, one project with three ideas, a voice and two draft versions."""
    with db_manager.user_context(mcp.user_id):
        save_business_survey_data(SaveBusinessSurveyRequest(
            survey_data={"business_name": "Hill Bakery", "industry": "Food"},
            timestamp="2026-11-01T10:00:00"))
        persist_projects([DropDownItem(id="p1", name="Bakery campaign")])
        save_project_data("p1", "project_survey",
                          {"q1_p1": {"value": "Summary", "timestamp": "t"}, "q2_p1": "Sourdough"},
                          "Generated Story")
        save_project_brainstorm_ideas("p1", [
            {"id": "i1", "title": "Why I bake", "description": "Intro", "content_type": "story",
             "platform": "Blog", "goal": "introduce"},
            {"id": "i2", "title": "The oven fire", "description": "d", "content_type": "story",
             "platform": "LinkedIn", "goal": "g"},
            {"id": "i3", "title": "Flour", "description": "d", "content_type": "how-to",
             "platform": "Blog", "goal": "g"},
        ])
        voice = save_voice(SaveVoiceRequest(name="Plain", voice_prompt="Write plainly."))
        set_project_voice("p1", SetProjectVoiceRequest(voice_id=voice["id"]))
        _history("p1", "i2", "2026-11-02T10:00:00", "<p>First <strong>draft</strong></p>")
        _history("p1", "i2", "2026-11-03T10:00:00", "<h2>Fire</h2><p>Second</p>",
                 fields="mcp:revised")
        item_stars.set_star("p1", "i3", True)
    return mcp


def test_overview_leads_with_starred_and_recent(campaign):
    overview = campaign.call("get_overview")
    assert [s["idea_id"] for s in overview["starred"]] == ["i3"]
    assert [r["idea_id"] for r in overview["recent"]] == ["i2"]
    assert overview["business_survey"]["status"] in ("started", "complete")
    project = overview["projects"][0]
    assert project["name"] == "Bakery campaign"
    assert (project["post_ideas"], project["drafted"], project["starred"]) == (3, 1, 1)
    assert project["voice"] == "Plain"
    assert overview["llm_in_use"] == "App Aftercare Default"
    # Never a key, URL or model.
    assert "APIkey" not in str(overview) and "sk-" not in str(overview)


def test_overview_for_an_empty_account(mcp):
    overview = mcp.call("get_overview")
    assert overview["starred"] == [] and overview["recent"] == [] and overview["projects"] == []
    assert overview["next_step"] == "Start with your business survey."


def test_business_survey_and_project(campaign):
    survey = campaign.call("get_business_survey")
    assert survey["answers"]["business_name"] == "Hill Bakery"
    project = campaign.call("get_project", project_id="p1")
    assert project["survey_answers"] == {"q1": "Summary", "q2": "Sourdough"}
    assert project["question_set"] == "Generated Story"
    assert project["voice"]["name"] == "Plain"


def test_post_ideas_in_order_with_flags(campaign):
    ideas = campaign.call("list_post_ideas", project_id="p1")["items"]
    assert [i["idea_id"] for i in ideas] == ["i1", "i2", "i3"]
    assert ideas[0]["introduces_series"] and not ideas[1]["introduces_series"]
    assert [i["starred"] for i in ideas] == [False, False, True]
    assert [i["has_draft"] for i in ideas] == [False, True, False]


def test_draft_formats_and_history(campaign):
    md = campaign.call("get_draft", project_id="p1", idea_id="i2")["draft"]
    assert md["text"] == "## Fire\n\nSecond" and md["source"] == "revised"
    html = campaign.call("get_draft", project_id="p1", idea_id="i2", format="html")["draft"]
    assert html["text"] == "<h2>Fire</h2><p>Second</p>"
    assert campaign.call("get_draft", project_id="p1", idea_id="i1")["message"] == "This idea has no draft yet."

    versions = campaign.call("get_draft_history", project_id="p1", idea_id="i2")["versions"]
    assert [v["text"] for v in versions] == ["## Fire\n\nSecond", "First **draft**"]
    assert versions[0]["llm"] == "App Aftercare Default"
    # The prompt sent to the LLM is never returned.
    assert all("query" not in v for v in versions)


def test_unknown_ids_say_so(campaign):
    assert "No project with that id." in campaign.call_error("get_project", project_id="nope")
    assert "No idea with that id." in campaign.call_error("get_draft", project_id="p1", idea_id="nope")


def test_another_users_ids_dont_exist(campaign):
    bob = campaign.registered_user("bob")
    bob_token = assistant_tokens.create(bob, "t", ["read"], 30)["token"]
    result = campaign.rpc("tools/call", {"name": "get_project", "arguments": {"project_id": "p1"}},
                          token=bob_token)["result"]
    assert result["isError"] and "No project with that id." in result["content"][0]["text"]


def test_voices_and_channels(campaign):
    voices = campaign.call("list_voices")["items"]
    assert [v["name"] for v in voices] == ["Plain"]
    channels = campaign.call("list_channels")["items"]
    names = {c["name"] for c in channels}
    assert names  # six seeded
    assert all(c["category"] in ("Social", "Owned", None) for c in channels)
    assert all("template" not in str(c).lower() for c in channels)


def test_resources(campaign):
    assert "Hill Bakery" in campaign.read_resource("aftercare://business-survey")
    assert campaign.read_resource("aftercare://projects/p1/ideas/i2/draft") == "## Fire\n\nSecond"
    assert "Bakery campaign" in campaign.read_resource("aftercare://projects/p1")


def test_read_tools_need_only_read(campaign):
    token = assistant_tokens.create(campaign.user_id, "r", ["read"], 30)["token"]
    names = campaign.tool_names(token=token)
    assert {"get_overview", "get_draft", "list_channels"} <= names
