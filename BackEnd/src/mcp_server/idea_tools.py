"""Post idea tools (CORE-39; skills 6 and 11 in CORE-33).

The assistant breaks a project into a series of post ideas, then adds, changes, removes
and stars them as the user decides. Two things it does deliberately:

- **Generating really replaces.** brainstorm_agent_invoke adds the new ideas alongside
  the old ones; the web app only drops the old ones when it next saves its in-memory
  list. Here, once new ideas were generated and saved, the old ones are removed in the
  same step (with their stars). Their drafts stay in history. It refuses without
  confirm_replace when ideas exist.
- **Single-idea edits rewrite the list from storage.** Order is storage order, so adding
  an idea at a position or editing one resaves the project's ideas through the same
  replace-all save Web uses - but from the stored rows (get_raw_ideas), never from a
  copy with read-time overlays - so ids, drafts and stars all stay attached.

Idea 1 introduces the series: it can only be replaced by asking for that explicitly.
"""

import uuid
from typing import Optional

from fastapi import HTTPException

import mcp_flags
from mcp_server import lookups
from mcp_server.context import user_tool

LIMITS = {"title": 200, "description": 2000, "content_type": 100, "goal": 500}


def _channel(platform: str, for_new_idea: bool) -> dict:
    from channels import find_channel, list_channels, list_enabled
    channel = find_channel(platform or "")
    if channel is None or (for_new_idea and not channel.get("enabled", True)):
        names = ", ".join(c["name"] for c in (list_enabled() if for_new_idea else list_channels()))
        raise HTTPException(status_code=400, detail=f"No channel called '{platform}'. Your channels are: {names}.")
    return channel


def _clean(fields: dict, for_new_idea: bool) -> tuple:
    """(clean fields, warnings). Raises 400 listing every problem."""
    problems, warnings, clean = [], [], {}
    for key, limit in LIMITS.items():
        if key not in fields or fields[key] is None:
            continue
        value = str(fields[key]).strip()
        if not value and key in ("title",):
            problems.append("title can't be empty.")
        elif len(value) > limit:
            problems.append(f"{key} must be at most {limit:,} characters.")
        clean[key] = value
    if problems:
        raise HTTPException(status_code=400, detail="Nothing was saved. " + " ".join(problems))
    if fields.get("platform") is not None:
        channel = _channel(fields["platform"], for_new_idea)
        clean["platform"] = channel["name"]
        types = channel.get("content_types") or []
        content_type = clean.get("content_type")
        if content_type and types and content_type.lower() not in {t.lower() for t in types}:
            warnings.append(f"'{content_type}' isn't one of {channel['name']}'s content types "
                            f"({', '.join(types)}). Saved anyway.")
    return clean, warnings


def _save(project_id: str, ideas: list) -> None:
    from project_brainstorming_ideas import save_project_brainstorm_ideas
    save_project_brainstorm_ideas(project_id, ideas)


def _result(project_id: str, idea_id: str, warnings: list) -> dict:
    idea = lookups.require_idea(project_id, idea_id)
    return {"idea": idea, **({"warnings": warnings} if warnings else {})}


@user_tool(scope="generate", story="CORE-39", title="Generate post ideas",
           llm_limit=("main._invoke_brainstorm_agent", mcp_flags.llm_rate_limit),
           description="""
Break a campaign project into a series of post ideas for its channels, from the saved
business survey and project survey. The first idea introduces the series. This REPLACES
the project's current ideas (their drafts stay in history but are no longer linked): if
it has ideas, it refuses until you ask the user and call again with confirm_replace:
true. Uses AI credit (one call).
""")
async def generate_post_ideas(project_id: str, confirm_replace: bool = False) -> dict:
    import question_sets
    from brainstorm_agent import brainstorm_agent_invoke, load_brainstorm_inputs
    from persist_data import get_project_data
    from project_brainstorming_ideas import get_raw_ideas

    lookups.require_project(project_id)
    existing = get_raw_ideas(project_id)
    if existing and not confirm_replace:
        drafted = len(lookups.draft_activity(project_id))
        raise HTTPException(status_code=409, detail=(
            f"This project already has {len(existing)} post ideas ({drafted} with drafts). "
            f"Generating again replaces the ideas. Their drafts stay in history but won't be "
            f"linked to the new ideas. Ask the user, then call again with confirm_replace: true."))

    data = get_project_data(project_id) or {}
    try:
        qset = question_sets.load_set(data.get("question_set") or "Default Question Set")
        answers = lookups.flatten_project_survey(project_id, data.get("survey_data") or {})
        missing = question_sets.unanswered(qset, answers)
    except HTTPException:
        missing = {}
    if missing:
        pages = "; ".join(f"{title}: {', '.join(qs)}" for title, qs in missing.items())
        raise HTTPException(status_code=400, detail=f"Answer the project survey first: {pages}")

    old_ids = {idea["id"] for idea in existing}
    await brainstorm_agent_invoke(load_brainstorm_inputs(project_id))
    new = [idea for idea in get_raw_ideas(project_id) if idea["id"] not in old_ids]
    if not new:
        raise HTTPException(status_code=422, detail=(
            "The AI's reply couldn't be read as post ideas, so nothing changed. Try again."))
    _save(project_id, new)  # drops the old ideas and their stars
    return {"post_ideas": lookups.ideas(project_id), "llm_calls_made": 1}


@user_tool(scope="write", story="CORE-39", title="Add a post idea",
           description="""
Add one post idea to a project. platform must be one of the user's enabled channels (see
list_channels); content_type should be one of that channel's content types. It goes
last unless you give a position. Position 1 is the idea that introduces the series:
taking it needs replace_introduction: true.
""")
def add_post_idea(project_id: str, title: str, description: str, content_type: str,
                  platform: str, goal: str, position: Optional[int] = None,
                  replace_introduction: bool = False) -> dict:
    from project_brainstorming_ideas import get_raw_ideas
    lookups.require_project(project_id)
    clean, warnings = _clean({"title": title, "description": description, "content_type": content_type,
                              "platform": platform, "goal": goal}, for_new_idea=True)
    ideas = get_raw_ideas(project_id)
    if position is not None and position < 1:
        raise HTTPException(status_code=400, detail="position starts at 1.")
    if position == 1 and ideas and not replace_introduction:
        raise HTTPException(status_code=400, detail=(
            "Position 1 is the idea that introduces the series. Ask the user, then pass "
            "replace_introduction: true, or choose another position."))
    idea = {"id": str(uuid.uuid4()), **clean}
    index = len(ideas) if position is None else min(position - 1, len(ideas))
    ideas.insert(index, idea)
    _save(project_id, ideas)
    return _result(project_id, idea["id"], warnings)


@user_tool(scope="write", idempotent=True, story="CORE-39", title="Edit a post idea",
           description="""
Change some of a post idea's fields (title, description, content_type, platform, goal).
Leave out what stays the same. Its draft, history and star stay attached.
""")
def update_post_idea(project_id: str, idea_id: str, title: Optional[str] = None,
                     description: Optional[str] = None, content_type: Optional[str] = None,
                     platform: Optional[str] = None, goal: Optional[str] = None) -> dict:
    from project_brainstorming_ideas import get_raw_ideas
    lookups.require_project(project_id)
    ideas = get_raw_ideas(project_id)
    target = next((i for i in ideas if i["id"] == idea_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail=lookups.NO_IDEA)
    changes = {"title": title, "description": description, "content_type": content_type,
               "platform": platform, "goal": goal}
    if all(v is None for v in changes.values()):
        raise HTTPException(status_code=400, detail="Give at least one field to change.")
    clean, warnings = _clean(changes, for_new_idea=False)
    if content_type is not None and platform is None and target.get("platform"):
        # Check the new content type against the idea's existing channel.
        _, more = _clean({"content_type": content_type, "platform": target["platform"]}, for_new_idea=False)
        warnings.extend(more)
        clean.pop("platform", None)
    target.update(clean)
    _save(project_id, ideas)
    return _result(project_id, idea_id, warnings)


@user_tool(scope="write", destructive=True, story="CORE-39", title="Delete a post idea",
           description="""
Delete one post idea. Without confirm: true it only shows what would be deleted
(including whether it has a draft); ask the user, then call again with confirm: true.
Its draft history is kept.
""")
def delete_post_idea(project_id: str, idea_id: str, confirm: bool = False) -> dict:
    from project_brainstorming_ideas import delete_project_brainstorm_idea
    idea = lookups.require_idea(project_id, idea_id)
    if not confirm:
        return {"would_delete": idea, "message": (
            "Nothing deleted yet. Ask the user, then call again with confirm: true."
            + (" This idea has a draft; its history is kept." if idea["has_draft"] else ""))}
    delete_project_brainstorm_idea(project_id, idea_id)
    return {"deleted": idea_id, "title": idea["title"]}


@user_tool(scope="write", idempotent=True, story="CORE-39, CORE-44", title="Star a post idea",
           description="""
Star (starred: true) or unstar an idea: the user's marker for what they're working on.
Stars show in the web app's Working on list and lead get_overview. Only star or unstar
when the user asks.
""")
def set_post_idea_star(project_id: str, idea_id: str, starred: bool) -> dict:
    from item_stars import set_star
    lookups.require_project(project_id)
    result = set_star(project_id, idea_id, starred)
    return {"idea_id": idea_id, **result}
