"""Shared set-up for tests that draft: a project with ideas in the current user's file,
and a stand-in for the content agent (rag_run.content_agent_create)."""


def seed_project(project_id="p", ideas=(), name="Project"):
    """A project row plus its ideas, as the web app would have saved them."""
    from project_brainstorming_ideas import save_project_brainstorm_ideas
    from project_creation import add_project
    add_project(project_id, name)
    if ideas:
        save_project_brainstorm_ideas(project_id, list(ideas))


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
