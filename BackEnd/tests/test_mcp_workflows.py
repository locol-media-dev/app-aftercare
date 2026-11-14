"""CORE-42: guided workflows as MCP prompts, and the Agent Skill bundle built from them."""

import os
import subprocess
import sys

import pytest

import assistant_tokens
import db_manager
from business_models import SaveBusinessSurveyRequest
from business_survey import save_business_survey_data
from mcp_server import workflows
from project_brainstorming_ideas import save_project_brainstorm_ideas
from test_no_hardcoded_channels import _pattern

PROMPTS = {"catch_me_up", "find_my_voice", "tell_my_business_story", "find_story_ideas",
           "start_a_campaign", "plan_the_series", "draft_the_posts", "polish_a_draft",
           "survey_to_first_draft"}
SECRET_ANSWER = "Our secret recipe uses rye"


def _get(mcp, name, token=None, **arguments):
    return mcp.rpc("prompts/get", {"name": name, "arguments": arguments}, token=token)


def _text(response):
    return " ".join(m["content"]["text"] for m in response["result"]["messages"])


@pytest.fixture
def project(mcp):
    pid = mcp.call("create_project", question_set="Tell your story", name="Origins")["project_id"]
    with db_manager.user_context(mcp.user_id):
        save_business_survey_data(SaveBusinessSurveyRequest(
            survey_data={"business_name": SECRET_ANSWER}, timestamp="2026-11-01T10:00:00"))
        save_project_brainstorm_ideas(pid, [{"id": "i1", "title": "Why I bake", "description": "d",
                                             "content_type": "story", "platform": "Blog", "goal": "g"}])
    mcp.call("save_draft", project_id=pid, idea_id="i1", text=f"A draft about {SECRET_ANSWER}")
    mcp.pid = pid
    return mcp


def test_the_nine_prompts_are_listed(mcp):
    prompts = mcp.rpc("prompts/list")["result"]["prompts"]
    assert {p["name"] for p in prompts} == PROMPTS
    assert all(p["description"] for p in prompts)
    polish = next(p for p in prompts if p["name"] == "polish_a_draft")
    assert {a["name"] for a in polish["arguments"]} == {"project_id", "idea_id"}


def test_prompts_carry_names_and_rules_but_no_content(project):
    for name, args in [("catch_me_up", {}), ("plan_the_series", {"project_id": project.pid}),
                       ("draft_the_posts", {"project_id": project.pid}),
                       ("polish_a_draft", {"project_id": project.pid, "idea_id": "i1"}),
                       ("survey_to_first_draft", {})]:
        text = _text(_get(project, name, **args))
        assert "Nothing is ever posted" in text
        assert SECRET_ANSWER not in text, name
    assert '"Why I bake"' in _text(_get(project, "polish_a_draft", project_id=project.pid, idea_id="i1"))
    assert '"Origins"' in _text(_get(project, "plan_the_series", project_id=project.pid))


def test_a_prompt_says_up_front_what_the_token_cant_do(mcp):
    token = assistant_tokens.create(mcp.user_id, "r", ["read"], 30)["token"]
    text = _text(_get(mcp, "find_my_voice", token=token))
    assert text.startswith("Before you start: this assistant token has no Edit or Generate access")
    assert not _text(_get(mcp, "catch_me_up", token=token)).startswith("Before you start")


def test_unknown_ids_in_prompt_arguments(mcp):
    response = _get(mcp, "plan_the_series", project_id="nope")
    assert "error" in response or "No project with that id." in str(response)


def test_workflow_text_names_no_channel():
    """The CORE-30 guard doesn't scan .md files, so the workflows get the same check here."""
    for flow in workflows.load_workflows():
        assert not _pattern().search(flow.body), flow.name
        assert not _pattern().search(flow.description), flow.name


def test_every_workflow_has_a_prompt():
    assert {w.name for w in workflows.load_workflows()} == PROMPTS


def test_the_committed_agent_skill_is_fresh():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    result = subprocess.run([sys.executable, os.path.join(root, "scripts", "build_agent_skill.py"), "--check"],
                            cwd=root, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
