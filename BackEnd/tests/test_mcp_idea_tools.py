"""CORE-39: post idea tools over MCP, and load_brainstorm_inputs."""

import json
import uuid

import pytest

import brainstorm_agent
import db_manager
import item_stars
from mcp_server import lookups
from persist_data import save_project_data
from project_brainstorming_ideas import get_raw_ideas


def _as(mcp):
    return db_manager.user_context(mcp.user_id)


@pytest.fixture
def fake_brainstorm(monkeypatch):
    state = {"ideas": [
        {"title": "Meet the bakery", "description": "Intro", "content_type": "story",
         "platform": "blog", "goal": "introduce"},
        {"title": "The oven fire", "description": "d", "content_type": "story",
         "platform": "LinkedIn", "goal": "g"},
    ], "prompts": []}

    class FakeAgent:
        async def invoke(self, prompt):
            state["prompts"].append(prompt)

            class R:
                output = json.dumps({"brainstorm_ideas": [dict(i) for i in state["ideas"]]})
            return R()

    monkeypatch.setattr(brainstorm_agent, "brainstorm_agent_create", lambda llm: FakeAgent())
    return state


@pytest.fixture
def project(mcp):
    created = mcp.call("create_project", question_set="Tell your story", name="Origins")
    pid = created["project_id"]
    mcp.call("save_project_survey_answers", project_id=pid,
             answers={"q1": "In my kitchen", "q8": ["Blog", "LinkedIn"]})
    mcp.pid = pid
    return mcp


def _ideas(mcp):
    return [i["title"] for i in mcp.call("list_post_ideas", project_id=mcp.pid)["items"]]


def test_brainstorm_inputs_mirror_what_web_sends(project):
    with _as(project):
        request = brainstorm_agent.load_brainstorm_inputs(project.pid)
    assert request.selected_channels == ["Blog", "LinkedIn"]
    q1 = request.strategic_survey["q1"]
    assert q1.value == "In my kitchen"
    assert q1.question == "use this information as background for the question"  # its llm_prompt
    assert q1.category == "business_story"
    assert request.strategic_survey["q8"].value == "Blog, LinkedIn"


def test_generate_then_the_replace_gate(project, fake_brainstorm):
    result = project.call("generate_post_ideas", project_id=project.pid)
    assert [i["title"] for i in result["post_ideas"]] == ["Meet the bakery", "The oven fire"]
    assert result["post_ideas"][0]["platform"] == "Blog"  # normalised to the channel name
    assert "Blog" in fake_brainstorm["prompts"][0]

    error = project.call_error("generate_post_ideas", project_id=project.pid)
    assert "already has 2 post ideas" in error and "confirm_replace" in error
    assert len(fake_brainstorm["prompts"]) == 1


def test_regenerating_really_replaces_and_drops_stars(project, fake_brainstorm):
    first = project.call("generate_post_ideas", project_id=project.pid)["post_ideas"]
    project.call("set_post_idea_star", project_id=project.pid, idea_id=first[1]["idea_id"], starred=True)
    fake_brainstorm["ideas"] = [{"title": "A new start", "description": "d", "content_type": "story",
                                 "platform": "Blog", "goal": "g"}]
    project.call("generate_post_ideas", project_id=project.pid, confirm_replace=True)
    assert _ideas(project) == ["A new start"]
    with _as(project):
        assert item_stars.starred_ids(project.pid) == {}


def test_an_unreadable_reply_changes_nothing(project, fake_brainstorm):
    project.call("generate_post_ideas", project_id=project.pid)
    fake_brainstorm["ideas"] = []
    error = project.call_error("generate_post_ideas", project_id=project.pid, confirm_replace=True)
    assert "couldn't be read as post ideas" in error
    assert _ideas(project) == ["Meet the bakery", "The oven fire"]


def test_add_validates_and_places(project, fake_brainstorm):
    project.call("generate_post_ideas", project_id=project.pid)
    added = project.call("add_post_idea", project_id=project.pid, title="Flour", description="d",
                         content_type="how-to", platform="BLOG", goal="g", position=2)
    assert added["idea"]["platform"] == "Blog"
    assert _ideas(project) == ["Meet the bakery", "Flour", "The oven fire"]

    error = project.call_error("add_post_idea", project_id=project.pid, title="x", description="d",
                               content_type="story", platform="Carrier pigeon", goal="g")
    assert "No channel called 'Carrier pigeon'" in error
    error = project.call_error("add_post_idea", project_id=project.pid, title="x", description="d",
                               content_type="story", platform="Blog", goal="g", position=1)
    assert "introduces the series" in error
    project.call("add_post_idea", project_id=project.pid, title="New intro", description="d",
                 content_type="story", platform="Blog", goal="g", position=1, replace_introduction=True)
    assert _ideas(project)[0] == "New intro"


def test_update_keeps_star_and_draft(project, fake_brainstorm):
    ideas = project.call("generate_post_ideas", project_id=project.pid)["post_ideas"]
    target = ideas[1]["idea_id"]
    project.call("set_post_idea_star", project_id=project.pid, idea_id=target, starred=True)
    with _as(project):
        conn = db_manager.get_db_connection()
        conn.execute("INSERT INTO query_history (id, project_id, item_id, raw_output, query_datetime) "
                     "VALUES (?, ?, ?, '<p>x</p>', '2026-11-01T10:00:00')", (str(uuid.uuid4()), project.pid, target))
        conn.commit()
        conn.close()
    result = project.call("update_post_idea", project_id=project.pid, idea_id=target, title="The big fire")
    assert result["idea"]["title"] == "The big fire"
    assert result["idea"]["starred"] and result["idea"]["has_draft"]
    with _as(project):
        stored = next(i for i in get_raw_ideas(project.pid) if i["id"] == target)
    assert "starred" not in stored and "generated_content" not in stored  # overlays not saved


def test_delete_previews_then_deletes(project, fake_brainstorm):
    ideas = project.call("generate_post_ideas", project_id=project.pid)["post_ideas"]
    target = ideas[1]["idea_id"]
    preview = project.call("delete_post_idea", project_id=project.pid, idea_id=target)
    assert preview["would_delete"]["title"] == "The oven fire"
    assert len(_ideas(project)) == 2
    project.call("delete_post_idea", project_id=project.pid, idea_id=target, confirm=True)
    assert _ideas(project) == ["Meet the bakery"]
    assert "No idea with that id." in project.call_error("delete_post_idea", project_id=project.pid,
                                                          idea_id=target, confirm=True)


def test_star_tool_matches_the_web_toggle(project, fake_brainstorm):
    ideas = project.call("generate_post_ideas", project_id=project.pid)["post_ideas"]
    star = project.call("set_post_idea_star", project_id=project.pid, idea_id=ideas[0]["idea_id"], starred=True)
    assert star["starred"] is True
    assert [s["idea_id"] for s in project.call("get_overview")["starred"]] == [ideas[0]["idea_id"]]
