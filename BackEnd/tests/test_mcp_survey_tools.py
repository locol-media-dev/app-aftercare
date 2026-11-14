"""CORE-37: the question-set loader, business survey tools and story ideas over MCP."""

import json

import pytest

import db_manager
import question_sets
import story_creation_agent
from mcp_server import lookups

COMPLETE = {
    "business_name": "Hill Bakery",
    "business_description": "Sourdough and pastries",
    "industry": "Food & Beverage",
    "target_audience": "Neighbours and cafes",
    "business_goals": ["Brand Awareness"],
}


@pytest.fixture
def fake_story_llm(monkeypatch):
    replies = {"output": json.dumps({"story_ideas": [
        {"title": "Why I bake", "story_angle": "a", "why_relevant": "b", "post_topics": [],
         "source": "hobby", "target_emotion": "Inspire"},
    ]})}
    calls = []

    class FakeAgent:
        async def invoke(self, prompt):
            calls.append(prompt)
            if isinstance(replies["output"], Exception):
                raise replies["output"]

            class R:
                output = replies["output"]
            return R()

    monkeypatch.setattr(story_creation_agent, "story_creation_agent_create", lambda llm: FakeAgent())
    return replies, calls


# ---- loader ----------------------------------------------------------------

def test_loader_reads_webs_question_sets():
    names = {s["name"] for s in question_sets.list_sets()}
    assert {"Generated Story", "Tell your story", "Default Question Set"} <= names
    assert "Business Survey" not in names  # project_survey: false
    business = question_sets.business_set()
    assert len(business.pages) == 4
    assert business.question("industry").type == "select"
    assert question_sets.load_set("Tell your story").question("q8").type == "channels"


def test_loader_refuses_unknown_names_and_paths(monkeypatch, tmp_path):
    with pytest.raises(Exception) as err:
        question_sets.load_set("../../etc/passwd")
    assert "Use list_question_sets" in str(err.value.detail)
    with pytest.raises(ValueError):
        question_sets._read("../BackEnd/pyproject.toml")


def test_validation_is_all_or_nothing():
    business = question_sets.business_set()
    clean, problems = question_sets.validate(business, {"business_name": "x", "industry": "Select Industry",
                                                        "nope": 1, "business_goals": "Brand Awareness"})
    assert len(problems) == 3 and "business_name" in clean
    _, problems = question_sets.validate(business, {"business_name": "x" * 5001})
    assert "too long" in problems[0]


# ---- business survey tools ---------------------------------------------------

def _stored(mcp):
    with db_manager.user_context(mcp.user_id):
        return lookups.business_survey()["answers"]


def test_questions_come_page_by_page(mcp):
    result = mcp.call("get_business_survey_questions")
    assert len(result["pages"]) == 4
    first = result["pages"][0]["questions"][0]
    assert first["question_id"] == "business_name" and first["required"] and first["answer"] is None
    assert result["still_unanswered"]


def test_answers_merge_and_report_whats_left(mcp):
    result = mcp.call("save_business_survey_answers", answers={"business_name": "Hill Bakery"})
    assert result["saved"] == ["business_name"]
    mcp.call("save_business_survey_answers", answers={"industry": "Food & Beverage"}, page=1)
    assert _stored(mcp) == {"business_name": "Hill Bakery", "industry": "Food & Beverage"}
    remaining = mcp.call("save_business_survey_answers",
                         answers={k: v for k, v in COMPLETE.items() if k not in ("business_name", "industry")})
    assert remaining["still_unanswered"] == {}
    assert mcp.call("get_business_survey")["status"] == "complete"


def test_a_bad_answer_saves_nothing(mcp):
    error = mcp.call_error("save_business_survey_answers",
                           answers={"business_name": "Hill Bakery", "industry": "Bakeries"})
    assert "Nothing was saved" in error and "industry" in error
    assert _stored(mcp) == {}


def test_page_restriction(mcp):
    error = mcp.call_error("save_business_survey_answers", answers={"business_goals": ["Brand Awareness"]}, page=1)
    assert "isn't on page 1" in error


# ---- story ideas -----------------------------------------------------------

def test_story_ideas_need_a_complete_survey(mcp, fake_story_llm):
    _, calls = fake_story_llm
    assert "Finish the business survey first" in mcp.call_error("generate_story_ideas")
    assert calls == []


def test_story_ideas_from_the_stored_survey_and_the_replace_gate(mcp, fake_story_llm):
    _, calls = fake_story_llm
    mcp.call("save_business_survey_answers", answers=COMPLETE)
    result = mcp.call("generate_story_ideas")
    assert [s["title"] for s in result["story_ideas"]] == ["Why I bake"]
    assert "Hill Bakery" in calls[0]  # built from what was saved, not sent by the client

    error = mcp.call_error("generate_story_ideas")
    assert "You already have 1 story ideas" in error and "confirm_replace" in error
    assert len(calls) == 1
    mcp.call("generate_story_ideas", confirm_replace=True)
    assert len(calls) == 2


def test_a_failed_reply_keeps_the_old_ideas(mcp, fake_story_llm):
    replies, _ = fake_story_llm
    mcp.call("save_business_survey_answers", answers=COMPLETE)
    mcp.call("generate_story_ideas")
    replies["output"] = "not json at all"
    assert "couldn't be read as story ideas" in mcp.call_error("generate_story_ideas", confirm_replace=True)
    replies["output"] = RuntimeError("provider down: sk-secret")
    error = mcp.call_error("generate_story_ideas", confirm_replace=True)
    assert "Something went wrong" in error and "sk-secret" not in error
    assert [s["title"] for s in mcp.call("list_story_ideas")["items"]] == ["Why I bake"]
