"""CORE-40: drafting, revising and saving posts over MCP."""

import pytest

import db_manager
import rag_run
from html_markdown import html_to_markdown, markdown_to_html
from mcp_server import lookups
from project_brainstorming_ideas import save_project_brainstorm_ideas


@pytest.fixture
def fake_writer(monkeypatch):
    state = {"replies": [], "prompts": [], "fail_on": None}

    class FakeAgent:
        llm_selected = {"id": "default", "name": "App Aftercare Default"}

        async def invoke(self, messages):
            prompt = str(messages)
            state["prompts"].append(prompt)
            if state["fail_on"] and state["fail_on"] in prompt:
                raise RuntimeError("provider exploded: sk-live-secret")

            class R:
                output = state["replies"].pop(0) if state["replies"] else "<p>A draft.</p>"
            return R()

    monkeypatch.setattr(rag_run, "content_agent_create", lambda llm=None, voice=None: FakeAgent())
    return state


@pytest.fixture
def ideas(mcp):
    pid = mcp.call("create_project", question_set="Tell your story", name="Origins")["project_id"]
    with db_manager.user_context(mcp.user_id):
        save_project_brainstorm_ideas(pid, [
            {"id": f"i{n}", "title": f"Post {n}", "description": "d", "content_type": "story",
             "platform": "Blog", "goal": "g"} for n in range(1, 6)])
    mcp.pid = pid
    return mcp


def test_drafts_a_few_ideas_and_records_where_they_came_from(ideas, fake_writer):
    fake_writer["replies"] = ["<h2>One</h2><p>First</p>", "<p>Second</p>"]
    result = ideas.call("generate_drafts", project_id=ideas.pid, idea_ids=["i1", "i2"])
    assert [r["status"] for r in result["results"]] == ["drafted", "drafted"]
    assert result["results"][0]["draft"] == "## One\n\nFirst"
    assert result["llm_calls_made"] == 2
    assert "Nothing has been posted" in result["message"]
    history = ideas.call("get_draft_history", project_id=ideas.pid, idea_id="i1")["versions"]
    assert history[0]["source"] == "generated"


def test_the_cap_is_checked_before_any_llm_call(ideas, fake_writer):
    error = ideas.call_error("generate_drafts", project_id=ideas.pid, idea_ids=["i1", "i2", "i3", "i4"])
    assert "Draft up to 3 posts per request" in error
    assert fake_writer["prompts"] == []


def test_one_failure_doesnt_stop_the_rest_and_says_nothing_secret(ideas, fake_writer):
    fake_writer["fail_on"] = "Post 2"
    results = ideas.call("generate_drafts", project_id=ideas.pid, idea_ids=["i1", "i2", "i3"])["results"]
    assert [r["status"] for r in results] == ["drafted", "failed", "drafted"]
    assert results[1]["reason"] == "The AI request failed or timed out. Try this one again."
    assert "sk-live-secret" not in str(results)


def test_unknown_ideas_are_refused(ideas, fake_writer):
    assert "No idea with that id: nope" in ideas.call_error("generate_drafts", project_id=ideas.pid, idea_ids=["nope"])


def test_revise_needs_a_draft_then_uses_the_instruction(ideas, fake_writer):
    assert "Draft this idea first." in ideas.call_error("revise_draft", project_id=ideas.pid,
                                                        idea_id="i1", instruction="Shorter")
    fake_writer["replies"] = ["<p>Long original draft.</p>", "<p>Short.</p>"]
    ideas.call("generate_drafts", project_id=ideas.pid, idea_ids=["i1"])
    revised = ideas.call("revise_draft", project_id=ideas.pid, idea_id="i1", instruction="Make it shorter")
    assert revised["draft"] == "Short."
    assert "Make it shorter" in fake_writer["prompts"][-1]
    assert "Long original draft." in fake_writer["prompts"][-1]  # {Content} is the current draft
    history = ideas.call("get_draft_history", project_id=ideas.pid, idea_id="i1")["versions"]
    assert [v["source"] for v in history] == ["revised", "generated"]


def test_save_draft_round_trips_markdown(ideas):
    text = "## Fire\n\nWe **nearly** lost the oven.\n\n- flour\n- water"
    saved = ideas.call("save_draft", project_id=ideas.pid, idea_id="i1", text=text)
    assert saved["draft"] == text
    latest = ideas.call("get_draft", project_id=ideas.pid, idea_id="i1")["draft"]
    assert latest["text"] == text and latest["source"] == "saved by hand"
    with db_manager.user_context(ideas.user_id):
        from domains.drafting import public as drafting
        version = drafting.current(ideas.pid, "i1")
    assert version.origin == "assistant_saved"
    assert any("insert" in op for op in version.delta)  # a Quill Delta, which the editor loads


def test_save_draft_strips_html_it_doesnt_allow(ideas):
    ideas.call("save_draft", project_id=ideas.pid, idea_id="i1", format="html",
               text="<p>Hi <script>alert(1)</script><b>there</b></p><iframe src=x></iframe>")
    html = ideas.call("get_draft", project_id=ideas.pid, idea_id="i1", format="html")["draft"]["text"]
    assert "<script" not in html and "<iframe" not in html and "<strong>there</strong>" in html


def test_markdown_in_escapes_raw_html():
    assert "<script>" not in markdown_to_html("hello <script>alert(1)</script>")
    assert html_to_markdown(markdown_to_html("a ~~b~~ *c*")) == "a ~~b~~ *c*"
