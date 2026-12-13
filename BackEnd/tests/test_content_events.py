"""Step 8, G3: the content events of contract 2.2 (04a §3, API-GAP-27). Each is
published from the domain service once the user's file has committed, carries ids
only, and can never cost the user the change it reports.
"""
import asyncio
import json

import pytest

import brainstorm_agent
import shared_db
import story_creation_agent
from conftest import example_plugin
from db_crypto import decrypt_value
from domains.campaigns import public as campaigns
from domains.drafting import service as drafting
from domains.story_discovery import public as story_discovery
from drafting_helpers import fake_agent, idea, save_profile, seed_project
from plugins import outbox
from plugins.events import CONTENT_EVENTS
from test_story_discovery import COMPLETE

SECRET_TEXT = "SECRET-USER-TEXT"


@pytest.fixture
def subscribed(user_db, plugins_config):
    plugins_config([example_plugin(subscriptions=[{"event": e, "mode": "async"} for e in CONTENT_EVENTS])])
    return user_db


def _events(name):
    with shared_db.connection() as conn:
        rows = conn.execute("SELECT envelope FROM plugin_outbox WHERE event = ? ORDER BY id", (name,)).fetchall()
    return [json.loads(decrypt_value(r[0]))["data"] for r in rows]


def test_profile_saved(subscribed):
    story_discovery.save_answers({"business_name": SECRET_TEXT})
    assert _events("profile.saved") == [{"user_id": subscribed, "version": 1}]


def test_stories_generated(subscribed, monkeypatch):
    class Agent:
        async def invoke(self, prompt):
            class R:
                output = json.dumps({"story_ideas": [{"title": SECRET_TEXT, "story_angle": "a",
                                                      "why_relevant": "b", "post_topics": ["x"]}]})
            return R()
    monkeypatch.setattr(story_creation_agent, "story_creation_agent_create", lambda llm: Agent())
    save_profile(COMPLETE)
    result = asyncio.run(story_discovery.generate_stories())
    [event] = _events("stories.generated")
    assert event["story_ids"] == [s["id"] for s in result["items"]] and event["set_id"]
    assert SECRET_TEXT not in json.dumps(event)


def test_project_created(subscribed):
    project = campaigns.create_project(SECRET_TEXT, "Tell your story")
    assert _events("project.created") == [{"user_id": subscribed, "project_id": project["id"],
                                           "question_set": "Tell your story"}]


def test_ideas_generated(subscribed, monkeypatch):
    class Agent:
        async def invoke(self, prompt):
            class R:
                output = json.dumps({"brainstorm_ideas": [
                    {"title": SECRET_TEXT, "description": "d", "content_type": "story",
                     "platform": "Reddit", "goal": "g"},
                    {"title": "Two", "description": "d", "content_type": "story", "platform": "Blog", "goal": "g"}]})
            return R()
    monkeypatch.setattr(brainstorm_agent, "brainstorm_agent_create", lambda llm: Agent())
    seed_project("p1", [], name="Bakery")
    result = asyncio.run(campaigns.generate_ideas("p1"))
    [event] = _events("ideas.generated")
    assert event["idea_ids"] == [i["id"] for i in result["items"]]
    assert str(event["list_version"]) == result["version"] and SECRET_TEXT not in json.dumps(event)


def test_content_generated_once_per_batch_and_per_revision(subscribed, monkeypatch):
    fake_agent(monkeypatch, reply=lambda prompt: f"<p>{SECRET_TEXT}</p>")
    seed_project("p1", [idea("a", "Reddit"), idea("b", "Blog")])
    results = asyncio.run(drafting.draft_batch("p1", ["a", "b"]))
    [batch] = _events("content.generated")
    assert [(v["idea_id"], v["version_id"], v["origin"]) for v in batch["versions"]] == \
        [(r["idea_id"], r["version"].id, "generated") for r in results]
    revised = asyncio.run(drafting.revise("p1", "a", prompt_text="Shorter", check_base=False))
    assert _events("content.generated")[1]["versions"] == [
        {"idea_id": "a", "version_id": revised.id, "origin": "revised"}]
    assert SECRET_TEXT not in json.dumps(_events("content.generated"))


def test_a_batch_that_drafted_nothing_sends_nothing(subscribed, monkeypatch):
    def fail(prompt):
        raise RuntimeError("no")
    fake_agent(monkeypatch, reply=fail)
    seed_project("p1", [idea("a", "Reddit")])
    asyncio.run(drafting.draft_batch("p1", ["a"]))
    assert _events("content.generated") == []


def test_content_saved(subscribed):
    seed_project("p1", [idea("a", "Reddit")])
    version = drafting.save_manual("p1", "a", html=f"<p>{SECRET_TEXT}</p>", base_version_id=None)
    assert _events("content.saved") == [{"user_id": subscribed, "project_id": "p1", "idea_id": "a",
                                         "version_id": version.id, "origin": "manual"}]


def test_a_refused_save_sends_nothing(subscribed):
    seed_project("p1", [idea("a", "Reddit")])
    drafting.save_manual("p1", "a", html="<p>one</p>", base_version_id=None)
    with pytest.raises(Exception):
        drafting.save_manual("p1", "a", html="<p>two</p>", base_version_id="stale")
    assert len(_events("content.saved")) == 1


def test_publish_never_breaks_the_change(subscribed, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("outbox down")
    monkeypatch.setattr(outbox, "enqueue", broken)
    assert story_discovery.save_answers({"business_name": "x"})["version"] == 1


def test_plugins_off_publish_opens_nothing(user_db, monkeypatch):
    monkeypatch.delenv("AFTERCARE_PLUGINS_ENABLED", raising=False)

    def no_db(*a, **k):
        raise AssertionError("opened the shared database with plugins off")
    monkeypatch.setattr(shared_db, "connection", no_db)
    story_discovery.save_answers({"business_name": "x"})
