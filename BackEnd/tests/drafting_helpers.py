"""Shared set-up for tests that draft: a project with ideas in the current user's file,
and a stand-in for the content agent (rag_run.content_agent_create)."""


def seed_project(project_id="p", ideas=(), name="Project"):
    """A project row plus its ideas, stored directly (D2 campaigns' repository). Each
    idea's platform is a channel name, stored as that channel's id."""
    from domains.campaigns import repository
    repository.insert_project(project_id, name)
    store_ideas(project_id, ideas)


def store_ideas(project_id, ideas):
    """Replace a project's ideas with `ideas` (dicts with a channel name as platform)."""
    from channels import find_channel
    from domains.campaigns import repository
    from domains.campaigns.model import PostIdea
    rows = []
    for item in ideas:
        channel = find_channel(item.get("platform") or "") or {}
        rows.append(PostIdea(id=item["id"], project_id=project_id, position=0,
                             title=item.get("title") or "", description=item.get("description") or "",
                             content_type=item.get("content_type") or "",
                             channel_id=channel.get("id") or item.get("platform") or "",
                             goal=item.get("goal") or ""))
    if rows:
        repository.replace_ideas(project_id, rows, None)


def idea(idea_id, platform="Reddit", title="T"):
    return {"id": idea_id, "title": title, "description": "D", "content_type": "story",
            "platform": platform, "goal": "G"}


def fake_agent(monkeypatch, reply=lambda prompt: "<p>A draft.</p>", llm_id="default", seen=None):
    """Replace the content agent. `reply(prompt_text)` makes each answer (or raises);
    `seen` (a list) collects (llm_name, voice_prompt, prompt_text) per call."""
    import rag_run

    def create(llm_name="default", voice_prompt=None):
        class Agent:
            llm_selected = {"id": llm_name or llm_id, "name": "Fake"}

            async def invoke(self, messages):
                text = str(messages)
                if seen is not None:
                    seen.append((llm_name, voice_prompt, text))

                class R:
                    output = reply(text)
                return R()
        return Agent()

    monkeypatch.setattr(rag_run, "content_agent_create", create)


def insert_version(project_id, idea_id, when, html="<p>draft</p>", origin="generated",
                   llm_id="default", template_id=None):
    """A draft version at a fixed time, so ordering doesn't depend on the clock."""
    import uuid
    from domains.drafting import repository
    from domains.drafting.model import DraftVersion
    return repository.insert(DraftVersion(
        id=str(uuid.uuid4()), project_id=project_id, idea_id=idea_id, channel_id="",
        origin=origin, html=html, delta=[], llm_id=llm_id, template_id=template_id,
        created_at=when))


def save_profile(answers: dict) -> None:
    """Store business-profile answers as they are (D1 repository; no validation)."""
    from domains.story_discovery import repository
    repository.save_profile(answers, None)


def store_stories(stories: list) -> None:
    """Store story ideas as the current set (D1 repository). Each is a dict in the shape
    the API returns: id, title, story_angle, why_relevant."""
    from domains.story_discovery import repository
    from domains.story_discovery.model import story_from_reply
    rows = [story_from_reply(s, s["id"], "set-1", n, "2026-11-01T10:00:00")
            for n, s in enumerate(stories, start=1)]
    repository.replace_stories(rows)
