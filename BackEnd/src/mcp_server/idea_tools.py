"""Post idea tools (CORE-39; skills 6 and 11 in CORE-33).

The assistant breaks a project into a series of post ideas, then adds, changes, removes
and stars them as the user decides. Everything goes through D2 campaigns
(domains/campaigns, step 4), the same functions as the web app's /api/v2 routes:

- **Generating really replaces**, in one transaction, and refuses without
  confirm_replace when ideas exist. The old ideas' stars and snippets go; their drafts
  stay in history.
- **Single-idea edits change one row.** Adding, editing or deleting an idea never
  resaves the list, so ids, drafts and stars all stay attached and nothing another
  client added meanwhile is lost.

Idea 1 introduces the series: it can only be replaced by asking for that explicitly.
"""

from typing import Optional

from fastapi import HTTPException

import mcp_flags
from mcp_server import lookups
from mcp_server.context import user_tool


def _result(change: dict) -> dict:
    warnings = change.get("warnings") or []
    return {"idea": lookups.mcp_idea(change["idea"]), **({"warnings": warnings} if warnings else {})}


@user_tool(scope="generate", story="CORE-39", title="Generate post ideas",
           llm_limit=("api.v2.campaigns.generate_ideas", mcp_flags.llm_rate_limit),
           description="""
Break a campaign project into a series of post ideas for its channels, from the saved
business survey and project survey. The first idea introduces the series. This REPLACES
the project's current ideas (their drafts stay in history but are no longer linked): if
it has ideas, it refuses until you ask the user and call again with confirm_replace:
true. Uses AI credit (one call).
""")
async def generate_post_ideas(project_id: str, confirm_replace: bool = False) -> dict:
    import question_sets
    from domains.campaigns import public as campaigns
    from domains.campaigns.public import project_survey as get_project_data

    lookups.require_project(project_id)
    existing = lookups.ideas(project_id)
    if existing and not confirm_replace:
        drafted = sum(1 for i in existing if i["has_draft"])
        raise HTTPException(status_code=409, detail=(
            f"This project already has {len(existing)} post ideas ({drafted} with drafts). "
            f"Generating again replaces the ideas. Their drafts stay in history but won't be "
            f"linked to the new ideas. Ask the user, then call again with confirm_replace: true."))

    data = get_project_data(project_id) or {}
    try:
        qset = question_sets.load_set(data.get("question_set") or campaigns.DEFAULT_SET)
        answers = lookups.flatten_project_survey(project_id, data.get("survey_data") or {})
        missing = question_sets.unanswered(qset, answers)
    except HTTPException:
        missing = {}
    if missing:
        pages = "; ".join(f"{title}: {', '.join(qs)}" for title, qs in missing.items())
        raise HTTPException(status_code=400, detail=f"Answer the project survey first: {pages}")

    await campaigns.generate_ideas(project_id, confirm_replace=True)
    return {"post_ideas": lookups.ideas(project_id), "llm_calls_made": 1}


@user_tool(scope="write", story="CORE-39", title="Add a post idea",
           description="""
Add one post idea to a project. platform must be one of the project's channels (the ones its
survey chose, else every enabled channel; see list_channels); content_type should be one
of that channel's content types. It goes
last unless you give a position. Position 1 is the idea that introduces the series:
taking it needs replace_introduction: true.
""")
def add_post_idea(project_id: str, title: str, description: str, content_type: str,
                  platform: str, goal: str, position: Optional[int] = None,
                  replace_introduction: bool = False) -> dict:
    from domains.campaigns import public as campaigns
    lookups.require_project(project_id)
    if position is not None and position < 1:
        raise HTTPException(status_code=400, detail="position starts at 1.")
    if position == 1 and lookups.ideas(project_id) and not replace_introduction:
        raise HTTPException(status_code=400, detail=(
            "Position 1 is the idea that introduces the series. Ask the user, then pass "
            "replace_introduction: true, or choose another position."))
    return _result(campaigns.add_idea(project_id, {
        "title": title, "description": description, "content_type": content_type,
        "platform": platform, "goal": goal}, position))


@user_tool(scope="write", idempotent=True, story="CORE-39", title="Edit a post idea",
           description="""
Change some of a post idea's fields (title, description, content_type, platform, goal).
Leave out what stays the same. Its draft, history and star stay attached.
""")
def update_post_idea(project_id: str, idea_id: str, title: Optional[str] = None,
                     description: Optional[str] = None, content_type: Optional[str] = None,
                     platform: Optional[str] = None, goal: Optional[str] = None) -> dict:
    from domains.campaigns import public as campaigns
    lookups.require_idea(project_id, idea_id)
    changes = {k: v for k, v in {"title": title, "description": description,
                                 "content_type": content_type, "platform": platform,
                                 "goal": goal}.items() if v is not None}
    if not changes:
        raise HTTPException(status_code=400, detail="Give at least one field to change.")
    return _result(campaigns.update_idea(project_id, idea_id, changes))


@user_tool(scope="write", destructive=True, story="CORE-39", title="Delete a post idea",
           description="""
Delete one post idea. Without confirm: true it only shows what would be deleted
(including whether it has a draft); ask the user, then call again with confirm: true.
Its draft history is kept.
""")
def delete_post_idea(project_id: str, idea_id: str, confirm: bool = False) -> dict:
    from domains.campaigns import public as campaigns
    idea = lookups.require_idea(project_id, idea_id)
    if not confirm:
        return {"would_delete": idea, "message": (
            "Nothing deleted yet. Ask the user, then call again with confirm: true."
            + (" This idea has a draft; its history is kept." if idea["has_draft"] else ""))}
    campaigns.delete_idea(project_id, idea_id)
    return {"deleted": idea_id, "title": idea["title"]}


@user_tool(scope="write", idempotent=True, story="CORE-39, CORE-44", title="Star a post idea",
           description="""
Star (starred: true) or unstar an idea: the user's marker for what they're working on.
Stars show on the web app's Hot List and lead get_overview. Only star or unstar
when the user asks.
""")
def set_post_idea_star(project_id: str, idea_id: str, starred: bool) -> dict:
    from domains.campaigns import public as campaigns
    lookups.require_idea(project_id, idea_id)
    result = campaigns.set_star(project_id, idea_id, starred)
    return {"idea_id": idea_id, **result}
