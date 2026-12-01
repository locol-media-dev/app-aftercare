"""The MCP interface against the running app (CORE-33 … CORE-42).

Talks to <QA_API_URL>/api/mcp as the QA account, with assistant tokens created through
the real 🔌 Connect an AI assistant page (conftest.assistant_tokens). Everything here
is made without an AI call, so no LLM is needed, except the tests marked `llm`.

Needs AFTERCARE_MCP_ENABLED on the deployment (Compose has it); skips otherwise.

What the BackEnd unit tests already prove hermetically (scopes, limits, tenancy, error
text) is checked here only as far as a real deployment can differ: the endpoint is
reachable through the real port or ingress, the real seed and question sets load, and
data written over MCP is what the next call reads back.
"""
from __future__ import annotations

import pytest

from mcp_client import McpClient, mcp_status

pytestmark = [pytest.mark.mcp, pytest.mark.writes]

EXPECTED_TOOLS = {
    "get_overview", "get_business_survey", "list_story_ideas", "list_projects", "get_project",
    "list_post_ideas", "get_draft", "get_draft_history", "list_voices", "list_channels",
    "get_business_survey_questions", "save_business_survey_answers", "generate_story_ideas",
    "list_question_sets", "create_project", "get_project_survey_questions",
    "save_project_survey_answers", "set_project_voice", "generate_post_ideas", "add_post_idea",
    "update_post_idea", "delete_post_idea", "set_post_idea_star", "generate_drafts",
    "revise_draft", "save_draft", "analyse_writing_samples", "save_voice", "update_voice",
}
READ_TOOLS = {
    "get_overview", "get_business_survey", "list_story_ideas", "list_projects", "get_project",
    "list_post_ideas", "get_draft", "get_draft_history", "list_voices", "list_channels",
    "get_business_survey_questions", "list_question_sets", "get_project_survey_questions",
}
PROMPTS = {"catch_me_up", "find_my_voice", "tell_my_business_story", "find_story_ideas",
           "start_a_campaign", "plan_the_series", "draft_the_posts", "polish_a_draft",
           "survey_to_first_draft"}


# ---- connecting ----------------------------------------------------------------

def test_no_token_or_a_bad_one_is_401(mcp_enabled):
    assert mcp_status(None) == 401
    assert mcp_status("aca_not-a-real-token-at-all-000000000000000") == 401


def test_initialize_names_the_server_and_its_rules(mcp: McpClient):
    result = mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "aftercare-qa", "version": "1"}})
    assert result["serverInfo"]["name"] == "app-aftercare"
    assert "Nothing is ever posted" in result["instructions"]
    assert "acts on the App Aftercare account this assistant was connected to" in result["instructions"]


def test_the_full_catalogue_is_offered(mcp: McpClient):
    assert mcp.tool_names() == EXPECTED_TOOLS
    assert mcp.prompt_names() == PROMPTS


def test_a_read_only_token_sees_and_does_only_reading(mcp_read_only: McpClient, campaign):
    assert mcp_read_only.tool_names() == READ_TOOLS
    error = mcp_read_only.call_error("set_post_idea_star", project_id=campaign.project_id,
                                     idea_id=campaign.ideas[0]["idea_id"], starred=True)
    assert "doesn't have Edit access" in error
    error = mcp_read_only.call_error("generate_drafts", project_id=campaign.project_id,
                                     idea_ids=[campaign.ideas[0]["idea_id"]])
    assert "doesn't have Generate access" in error


# ---- reading ---------------------------------------------------------------------

def test_overview_shape(mcp: McpClient):
    overview = mcp.call("get_overview")
    for key in ("starred", "recent", "business_survey", "story_ideas", "projects", "llm_in_use"):
        assert key in overview
    assert overview["business_survey"]["status"] in ("not started", "started", "complete")
    # The model in use by name only: never a key, URL or model id.
    assert "APIkey" not in str(overview) and "sk-" not in str(overview)


def test_channels_and_question_sets_come_from_the_deployment(mcp: McpClient):
    channels = mcp.call("list_channels")["items"]
    assert channels and all({"name", "content_types", "guidance", "max_length"} <= set(c) for c in channels)
    sets = {s["name"] for s in mcp.call("list_question_sets")["items"]}
    assert {"Generated Story", "Tell your story", "Default Question Set"} <= sets


def test_business_survey_questions_load(mcp: McpClient):
    questions = mcp.call("get_business_survey_questions")
    assert len(questions["pages"]) == 4
    ids = {q["question_id"] for page in questions["pages"] for q in page["questions"]}
    assert {"business_name", "industry", "target_audience"} <= ids


def test_unknown_ids_say_so(mcp: McpClient):
    assert "No project with that id." in mcp.call_error("get_project", project_id="no-such-project")


# ---- a campaign, start to finish, without AI ---------------------------------------

def test_campaign_created_over_mcp_reads_back(mcp: McpClient, campaign):
    project = mcp.call("get_project", project_id=campaign.project_id)
    assert project["name"] == campaign.name and project["question_set"] == "Tell your story"
    assert campaign.name in {p["name"] for p in mcp.call("list_projects")["items"]}
    ideas = mcp.call("list_post_ideas", project_id=campaign.project_id)["items"]
    assert [i["title"] for i in ideas] == [i["title"] for i in campaign.ideas]
    assert ideas[0]["introduces_series"] and ideas[0]["platform"] == campaign.channel


def test_project_survey_answers_merge(mcp: McpClient, campaign):
    mcp.call("save_project_survey_answers", project_id=campaign.project_id,
             answers={"q1": "In a garden shed", "q8": [campaign.channel.lower()]})
    mcp.call("save_project_survey_answers", project_id=campaign.project_id,
             answers={"q2": "Local cafes"})
    answers = mcp.call("get_project", project_id=campaign.project_id)["survey_answers"]
    assert answers["q1"] == "In a garden shed" and answers["q2"] == "Local cafes"
    assert answers["q8"] == [campaign.channel]  # canonical channel name
    error = mcp.call_error("save_project_survey_answers", project_id=campaign.project_id,
                           answers={"q8": ["Carrier pigeon"]})
    assert "Nothing was saved" in error


def test_editing_ideas(mcp: McpClient, campaign):
    second = campaign.ideas[1]["idea_id"]
    updated = mcp.call("update_post_idea", project_id=campaign.project_id, idea_id=second,
                       goal="build trust")
    assert updated["idea"]["goal"] == "build trust"
    error = mcp.call_error("add_post_idea", project_id=campaign.project_id, title="x", description="d",
                           content_type="story", platform=campaign.channel, goal="g", position=1)
    assert "introduces the series" in error
    preview = mcp.call("delete_post_idea", project_id=campaign.project_id, idea_id=second)
    assert preview["would_delete"]["idea_id"] == second
    assert len(mcp.call("list_post_ideas", project_id=campaign.project_id)["items"]) == 2


def test_stars_lead_the_overview(mcp: McpClient, campaign):
    first = campaign.ideas[0]["idea_id"]
    assert mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=first,
                    starred=True)["starred"] is True
    starred = mcp.call("get_overview")["starred"]
    assert starred and starred[0]["idea_id"] == first
    assert starred[0]["project_name"] == campaign.name
    mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=first, starred=False)
    assert first not in {s["idea_id"] for s in mcp.call("get_overview")["starred"]}


def test_saved_draft_round_trips_and_counts_as_recent(mcp: McpClient, campaign):
    idea = campaign.ideas[1]["idea_id"]
    text = "## The first customer\n\nShe came in for **one** loaf.\n\n- rye\n- spelt"
    saved = mcp.call("save_draft", project_id=campaign.project_id, idea_id=idea, text=text)
    assert saved["draft"] == text and "Nothing has been posted" in saved["message"]
    draft = mcp.call("get_draft", project_id=campaign.project_id, idea_id=idea)["draft"]
    assert draft["text"] == text and draft["source"] == "saved by hand"
    assert "<strong>one</strong>" in mcp.call("get_draft", project_id=campaign.project_id,
                                              idea_id=idea, format="html")["draft"]["text"]
    assert mcp.read_resource(f"aftercare://projects/{campaign.project_id}/ideas/{idea}/draft") == text
    assert idea in {r["idea_id"] for r in mcp.call("get_overview")["recent"]}


def test_saved_html_is_reduced_to_safe_tags(mcp: McpClient, campaign):
    idea = campaign.ideas[0]["idea_id"]
    mcp.call("save_draft", project_id=campaign.project_id, idea_id=idea, format="html",
             text="<p>Hi <script>alert(1)</script><b>there</b></p>")
    html = mcp.call("get_draft", project_id=campaign.project_id, idea_id=idea, format="html")["draft"]["text"]
    assert "<script" not in html and "<strong>there</strong>" in html


def test_voices(mcp: McpClient, campaign):
    voice = mcp.call("save_voice", name=f"{campaign.name} voice", prompt="Short sentences. Plain words.")
    mcp.call("set_project_voice", project_id=campaign.project_id, voice_id=voice["voice_id"])
    assert mcp.call("get_project", project_id=campaign.project_id)["voice"]["name"] == f"{campaign.name} voice"
    assert "Paste a bit more" in mcp.call_error("analyse_writing_samples", samples="too short")


def test_prompts_carry_names_not_content(mcp: McpClient, campaign):
    idea = campaign.ideas[1]["idea_id"]
    mcp.call("save_draft", project_id=campaign.project_id, idea_id=idea, text="SECRET-DRAFT-TEXT")
    text = mcp.get_prompt("polish_a_draft", project_id=campaign.project_id, idea_id=idea)
    assert campaign.name in text and "Nothing is ever posted" in text
    assert "SECRET-DRAFT-TEXT" not in text


def test_replacing_needs_confirmation(mcp: McpClient, campaign):
    error = mcp.call_error("generate_post_ideas", project_id=campaign.project_id)
    assert "confirm_replace" in error  # refused before any AI call: the project has ideas


def test_draft_cap_is_checked_before_any_ai_call(mcp: McpClient, campaign):
    ids = [i["idea_id"] for i in campaign.ideas] * 2
    assert "Draft up to" in mcp.call_error("generate_drafts", project_id=campaign.project_id, idea_ids=ids)


# ---- with a real AI call -----------------------------------------------------------

@pytest.mark.llm
def test_generate_and_revise_a_draft(mcp: McpClient, campaign):
    idea = campaign.ideas[0]["idea_id"]
    result = mcp.call("generate_drafts", project_id=campaign.project_id, idea_ids=[idea])
    assert result["results"][0]["status"] == "drafted", result
    revised = mcp.call("revise_draft", project_id=campaign.project_id, idea_id=idea,
                       instruction="Make it two sentences shorter.")
    assert revised["draft"]
    sources = [v["source"] for v in mcp.call("get_draft_history", project_id=campaign.project_id,
                                             idea_id=idea)["versions"][:2]]
    assert sources == ["revised", "generated"]
