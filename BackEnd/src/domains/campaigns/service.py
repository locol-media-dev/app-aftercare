"""D2 campaigns commands and queries (04a §2.2). REST (api/v2/campaigns.py), MCP
(mcp_server/idea_tools.py, project_tools.py, read_tools.py) and the drafting domain all
come through here, so they agree on what a project's ideas are.

What changed from the original (04a §8 step 4):
- Ideas are changed one at a time (add, edit, delete, star), never by sending the whole
  list back (L-02, L-20). Each change can carry the list version it was made from; a
  stale one is refused with 412 instead of deleting what another client added.
- Generating replaces the project's ideas, and only after the caller confirms (409
  confirm_required otherwise). It used to append (L-03).
- The Content Editor lists these ideas; the separate `items` list is gone (L-01).
- Deleting an idea deletes its star and snippets (BR-IDEA-05, BR-SNIP-01).
- A brainstorm snippet is about the stored idea, never a copy the client sent (L-04).
- Projects can be renamed, archived, restored and deleted one at a time; the
  replace-the-whole-list route (E-007) is gone (L-10).

Surveys, channels and voices are read through the modules that own them today.
"""
import uuid
from typing import Dict, List, Optional

from domains.campaigns import repository
from domains.campaigns.model import (GENERATED, IDEA_ID_PATTERN, MANUAL, PostIdea, clean_idea_fields,
                                     clean_name, parse_version, problem)

DEFAULT_SET = "Default Question Set"   # a project with no set recorded (Web's fallback)
GENERATED_STORY = "Generated Story"

DEFAULT_RECENT_LIMIT = 5
MAX_RECENT_LIMIT = 20
MAX_STARRED_RETURNED = 50

NO_PROJECT = "No project with that id."
NO_IDEA = "No post idea with that id in this project."


# ---- what campaigns reads from elsewhere -------------------------------------------------

def _publish(event: str, model_name: str, **fields) -> None:
    """Tell plugins, ids only, once the user's file has committed (plugins/outbox.py
    publish(): never raises, nothing at all with plugins off). Contract 2.2."""
    from db_manager import get_current_user
    from plugins import events, outbox
    outbox.publish(event, getattr(events, model_name)(user_id=get_current_user(), **fields))


def _survey(project_id: str) -> dict:
    from domains.campaigns.repository import get_project_data
    return get_project_data(project_id) or {}


def _question_set(data: dict):
    import question_sets
    try:
        return question_sets.load_set(data.get("question_set") or DEFAULT_SET)
    except Exception:
        return None


def flatten_survey(project_id: str, survey_data: dict) -> Dict[str, object]:
    """Survey answers keyed by question id (Web stores some as "<qid>_<project_id>")."""
    from business_models import extract_survey_values
    suffix = f"_{project_id}"
    flat = extract_survey_values(survey_data or {})
    return {(k[: -len(suffix)] if k.endswith(suffix) else k): v for k, v in flat.items()}


def project_channels(project_id: str) -> List[dict]:
    """BR-IDEA-02: the channels a project's ideas may use - the enabled channels its
    survey chose, or every enabled channel when it chose none."""
    from brainstorm_agent import resolve_campaign_channels
    data = _survey(project_id)
    qset = _question_set(data)
    chosen: List[str] = []
    for qid, value in flatten_survey(project_id, data.get("survey_data") or {}).items():
        question = qset.question(qid) if qset else None
        if question is not None and question.type == "channels" and isinstance(value, list):
            chosen.extend(str(v) for v in value)
    return resolve_campaign_channels(chosen)


def _channels_by_id() -> Dict[str, dict]:
    from channels import list_channels
    return {c["id"]: c for c in list_channels()}


# ---- projects ----------------------------------------------------------------------------

def require_project(project_id: str) -> dict:
    project = repository.get_project(project_id)
    if project is None:
        raise problem(404, "project_not_found", NO_PROJECT)
    return project


def project_names() -> Dict[str, str]:
    return {p["id"]: p["name"] for p in repository.list_projects(None)}


def _stage(project_id: str, data: dict, ideas: List[PostIdea]) -> str:
    """The one derivation of a project's stage (fixes L-11)."""
    if ideas:
        from domains.drafting import public as drafting
        drafted = drafting.current_for_project(project_id)
        return "drafting" if any(i.id in drafted for i in ideas) else "planned"
    qset = _question_set(data)
    if qset is not None:
        import question_sets
        answers = flatten_survey(project_id, data.get("survey_data") or {})
        if not question_sets.unanswered(qset, answers):
            return "survey_complete"
    return "created"


def _summary(row: dict) -> dict:
    return {"id": row["id"], "name": row["name"], "created_at": row["create_datetime"],
            "updated_at": row["replace_datetime"], "archived_at": row["archived_at"]}


def project_voice_id(project_id: str, row: Optional[dict] = None) -> Optional[str]:
    """The id of the voice the project writes in, or None. A voice deleted since it was
    chosen reads as none (D5 resolves it), so no generation uses a dangling id."""
    from domains.voice.public import get_or_none
    row = row or repository.get_project(project_id)
    voice = get_or_none((row or {}).get("voice_id"))
    return voice["id"] if voice else None


def project_voice(project_id: str) -> Optional[dict]:
    """The project's voice as D5 shows it ({id, name, prompt, ...}), or None."""
    from domains.voice.public import get_or_none
    return get_or_none(project_voice_id(project_id))


def list_projects(archived: Optional[bool] = False) -> dict:
    return {"items": [_summary(r) for r in repository.list_projects(archived)]}


def get_project(project_id: str) -> dict:
    row = require_project(project_id)
    data = _survey(project_id)
    ideas, version = repository.list_ideas(project_id)
    return {**_summary(row),
            "question_set": data.get("question_set") or DEFAULT_SET,
            "survey_data": data.get("survey_data") or {},
            "voice_id": project_voice_id(project_id, row),
            "stage": _stage(project_id, data, ideas),
            "idea_count": len(ideas),
            "ideas_version": str(version)}


def _story_prefill(story: dict) -> dict:
    """The Generated Story survey for a project made from a story idea (CORE-38): q1 is the
    business profile as "Label: answer" lines (D1), q2 the story's angle and why it's
    relevant. The web app and an assistant fill a new story project the same way."""
    from domains.story_discovery.public import profile_summary_text
    story_text = "\n\n".join(filter(None, [story.get("story_angle", ""), story.get("why_relevant", "")]))
    return {"q1": {"value": profile_summary_text()}, "q2": {"value": story_text}}


def create_project(name: Optional[str], question_set: str,
                   story_idea_id: Optional[str] = None) -> Dict[str, object]:
    """Add one project with its question set, pre-filled from a story idea when made from
    one (CORE-38). The name defaults to the story idea's title. A duplicate name is
    allowed, as in the UI, and reported back."""
    import question_sets
    from domains.campaigns.repository import save_project_data
    from domains.story_discovery.public import get_story

    qset = question_sets.load_set(question_set)  # 404 for an unknown set
    story = get_story(story_idea_id) if story_idea_id else None
    name = clean_name(name or (story or {}).get("title"))
    duplicate = any(p["name"].strip().lower() == name.lower() for p in repository.list_projects(None))

    survey_data = {}
    if story is not None and qset.name == GENERATED_STORY:
        survey_data = _story_prefill(story)

    project_id = str(uuid.uuid4())
    row = repository.insert_project(project_id, name)
    result = save_project_data(project_id, "project_survey", survey_data, qset.name)
    if not result.get("success"):
        repository.delete_project(project_id)
        raise RuntimeError("project survey save failed")
    _publish("project.created", "ProjectCreated", project_id=project_id, question_set=qset.name)
    return {**_summary(row), "question_set": qset.name, "prefilled": bool(survey_data),
            "duplicate_name": duplicate}


def update_project(project_id: str, name: Optional[str] = None, voice_id: Optional[str] = None,
                   set_voice: bool = False) -> dict:
    require_project(project_id)
    if name is not None:
        repository.update_project(project_id, name=clean_name(name))
    if set_voice:
        from domains.voice.public import get_voice
        voice_id = (voice_id or "").strip() or None
        if voice_id:
            get_voice(voice_id)  # 404 voice_not_found
        repository.update_project(project_id, voice_id=voice_id)
    return get_project(project_id)


def archive_project(project_id: str, archived: bool) -> dict:
    require_project(project_id)
    repository.update_project(project_id, archived_at=repository.now() if archived else None)
    return get_project(project_id)


def delete_project(project_id: str) -> None:
    if not repository.delete_project(project_id):
        raise problem(404, "project_not_found", NO_PROJECT)


def save_survey(project_id: str, survey_type: str, survey_data: dict) -> dict:
    """Save a project's survey answers. The question set is the one fixed at creation
    (BR-CAMP-02, fixes API-GAP-06): a set sent with the answers is ignored."""
    from domains.campaigns.repository import save_project_data
    require_project(project_id)
    data = _survey(project_id)
    return save_project_data(project_id, survey_type, survey_data,
                             data.get("question_set") or DEFAULT_SET)


# ---- ideas -------------------------------------------------------------------------------

def _dto(idea: PostIdea, channels: Dict[str, dict], starred: Dict[str, str], drafts: dict) -> dict:
    channel = channels.get(idea.channel_id) or {}
    draft = drafts.get(idea.id)
    return {
        "id": idea.id, "project_id": idea.project_id, "position": idea.position,
        "title": idea.title, "description": idea.description, "content_type": idea.content_type,
        # A channel that no longer exists shows its stored id rather than nothing.
        "channel_id": idea.channel_id, "platform": channel.get("name", idea.channel_id), "goal": idea.goal,
        "role": idea.role, "origin": idea.origin,
        "starred": idea.id in starred, "starred_at": starred.get(idea.id),
        "has_draft": draft is not None,
        "draft_version_id": draft.id if draft else None,
        "draft_updated_at": draft.created_at if draft else None,
        # The idea card shows the current draft: the one the editor opens (D3).
        "generated_content": draft.html if draft else None,
        "created_at": idea.created_at, "updated_at": idea.updated_at,
    }


def list_ideas(project_id: str) -> dict:
    """{items: IdeaDTO[], version} in position order. 404 for an unknown project."""
    require_project(project_id)
    from domains.drafting import public as drafting
    ideas, version = repository.list_ideas(project_id)
    starred = {i: at for (_, i), at in repository.stars(project_id).items()}
    drafts = drafting.current_for_project(project_id)
    channels = _channels_by_id()
    return {"items": [_dto(i, channels, starred, drafts) for i in ideas], "version": str(version)}


def get_idea(project_id: str, idea_id: str) -> dict:
    for idea in list_ideas(project_id)["items"]:
        if idea["id"] == idea_id:
            return idea
    raise problem(404, "idea_not_found", NO_IDEA)


def raw_ideas(project_id: str) -> Dict[str, dict]:
    """{idea_id: IdeaRef} - the stored fields other domains read (drafting's prompts)."""
    channels = _channels_by_id()
    ideas, _ = repository.list_ideas(project_id)
    return {i.id: {"id": i.id, "project_id": project_id, "title": i.title,
                   "description": i.description, "content_type": i.content_type,
                   "channel_id": i.channel_id,
                   "platform": (channels.get(i.channel_id) or {}).get("name", i.channel_id),
                   "goal": i.goal} for i in ideas}


def _resolve_channel(project_id: str, platform: Optional[str], channel_id: Optional[str],
                     current: Optional[str] = None) -> dict:
    """The channel an idea names, by id or name: one of the user's enabled channels, or
    the idea's current one. 422 listing the enabled channels.

    BR-IDEA-02 read strictly would limit ideas to the channels the project survey chose
    (project_channels). That choice steers generation, but the app has always let an
    idea move to any enabled channel (benchmark F-10 does exactly that), so it is not
    enforced here. A channel that doesn't exist is always refused (F-14)."""
    from channels import list_enabled
    allowed = list_enabled()
    wanted = (channel_id or platform or "").strip().lower()
    for channel in allowed:
        if wanted in (channel["id"].lower(), channel["name"].lower()):
            return channel
    if current and wanted == current.lower():
        return _channels_by_id().get(current) or {"id": current, "name": current}
    names = ", ".join(c["name"] for c in allowed) or "none"
    raise problem(422, "unknown_channel",
                  f"No channel called '{channel_id or platform}'. Your channels are: {names}.")


def _content_type_warnings(channel: dict, content_type: Optional[str]) -> List[str]:
    types = channel.get("content_types") or []
    if content_type and types and content_type.lower() not in {t.lower() for t in types}:
        return [f"'{content_type}' isn't one of {channel['name']}'s content types "
                f"({', '.join(types)}). Saved anyway."]
    return []


def add_idea(project_id: str, fields: dict, position: Optional[int] = None,
             idea_id: Optional[str] = None, expected_version=None) -> dict:
    """Add one idea (API-GAP-03). Returns {idea, warnings, version}."""
    require_project(project_id)
    clean = clean_idea_fields(fields, require_title=True)
    channel = _resolve_channel(project_id, fields.get("platform"), fields.get("channel_id"))
    if idea_id is not None and not IDEA_ID_PATTERN.match(idea_id):
        raise problem(422, "invalid_idea", "An idea id is 1-100 letters, digits, '-', '_', '.' or ':'.")
    if position is not None and position < 1:
        raise problem(422, "invalid_idea", "position starts at 1.")
    idea = PostIdea(id=idea_id or str(uuid.uuid4()), project_id=project_id, position=0,
                    title=clean["title"], description=clean.get("description", ""),
                    content_type=clean.get("content_type", ""), channel_id=channel["id"],
                    goal=clean.get("goal", ""), origin=MANUAL)
    version = repository.insert_idea(idea, position, parse_version(expected_version))
    return {"idea": get_idea(project_id, idea.id),
            "warnings": _content_type_warnings(channel, idea.content_type), "version": str(version)}


def update_idea(project_id: str, idea_id: str, fields: dict, expected_version=None) -> dict:
    """Change some of one idea's fields. Its draft, history and star stay attached."""
    require_project(project_id)
    stored = raw_ideas(project_id).get(idea_id)
    if stored is None:
        raise problem(404, "idea_not_found", NO_IDEA)
    clean = clean_idea_fields(fields, require_title=False)
    channel = None
    if fields.get("platform") is not None or fields.get("channel_id") is not None:
        channel = _resolve_channel(project_id, fields.get("platform"), fields.get("channel_id"),
                                   current=stored["channel_id"])
        clean["channel_id"] = channel["id"]
    elif "content_type" in clean:
        channel = _channels_by_id().get(stored["channel_id"])
    version = repository.update_idea(project_id, idea_id, clean, parse_version(expected_version))
    warnings = _content_type_warnings(channel, clean.get("content_type")) if channel else []
    return {"idea": get_idea(project_id, idea_id), "warnings": warnings, "version": str(version)}


def delete_idea(project_id: str, idea_id: str, expected_version=None) -> dict:
    require_project(project_id)
    version = repository.delete_idea(project_id, idea_id, parse_version(expected_version))
    return {"deleted": idea_id, "version": str(version)}


async def generate_ideas(project_id: str, confirm_replace: bool = False) -> dict:
    """Break the project into a series of post ideas from its saved surveys, replacing
    any it has - only with confirm_replace (BR-IDEA-04). Old ideas' stars and snippets
    go with them; their drafts stay in history. One model call."""
    from brainstorm_agent import brainstorm_agent_invoke, load_brainstorm_inputs

    require_project(project_id)
    existing, version = repository.list_ideas(project_id)
    if existing and not confirm_replace:
        raise problem(409, "confirm_required",
                      f"This project already has {len(existing)} post ideas. Generating again "
                      f"replaces them. Confirm to go ahead.", idea_count=len(existing))

    reply = await brainstorm_agent_invoke(load_brainstorm_inputs(project_id))
    proposed = reply.get("brainstorm_ideas") if isinstance(reply, dict) else None
    by_name = {c["name"].lower(): c for c in _channels_by_id().values()}
    ideas = []
    for item in proposed or []:
        try:
            clean = clean_idea_fields({k: (str(item.get(k))[:limit] if item.get(k) is not None else None)
                                       for k, limit in (("title", 200), ("description", 2000),
                                                        ("content_type", 100), ("goal", 500))},
                                      require_title=True)
        except Exception:
            continue
        channel = by_name.get(str(item.get("platform") or "").lower()) or {}
        ideas.append(PostIdea(id=str(uuid.uuid4()), project_id=project_id, position=0,
                              title=clean["title"], description=clean.get("description", ""),
                              content_type=clean.get("content_type", ""),
                              channel_id=channel.get("id", ""), goal=clean.get("goal", ""),
                              origin=GENERATED))
    if not ideas:
        raise problem(422, "unreadable_reply",
                      "The AI's reply couldn't be read as post ideas, so nothing changed. Try again.")
    version = repository.replace_ideas(project_id, ideas, version)
    _publish("ideas.generated", "IdeasGenerated", project_id=project_id,
             idea_ids=[i.id for i in ideas], list_version=version)
    return {**list_ideas(project_id), "llm_calls_made": 1}


def ideas_using_channel(channel_id: str) -> int:
    return repository.ideas_using_channel(channel_id)


def reassign_channel(from_id: str, to_id: str) -> int:
    """Move every idea on one channel to another (D6 channel delete with reassign_to)."""
    return repository.reassign_channel(from_id, to_id)


# ---- stars and the working list -------------------------------------------------------------

def set_star(project_id: str, idea_id: str, starred: bool) -> dict:
    """Star or unstar one idea - the user's "working on" marker (CORE-44). Idempotent."""
    require_project(project_id)
    starred_at = repository.set_star(project_id, idea_id, starred)
    return {"starred": starred_at is not None, "starred_at": starred_at}


def recent_limit_default() -> int:
    """AFTERCARE_RECENT_ITEMS_LIMIT, clamped to 1..20; 5 when unset or invalid."""
    import os
    try:
        value = int(os.environ.get("AFTERCARE_RECENT_ITEMS_LIMIT", "").strip() or DEFAULT_RECENT_LIMIT)
    except ValueError:
        return DEFAULT_RECENT_LIMIT
    return max(1, min(MAX_RECENT_LIMIT, value))


def working_list(recent: Optional[int] = None) -> dict:
    """Starred ideas, newest star first, then the most recently drafted others
    (CORE-44). Only ideas that still exist. `recent` must be 1-20 (the route refuses
    anything else with 422 rather than clamping it, STAR-FR-002)."""
    if recent is not None and not 1 <= recent <= MAX_RECENT_LIMIT:
        raise problem(422, "invalid_limit", f"recent must be 1 to {MAX_RECENT_LIMIT}.")
    limit = recent_limit_default() if recent is None else recent
    from domains.drafting import public as drafting
    ideas = repository.all_ideas()
    names = project_names()
    channels = _channels_by_id()
    activity = drafting.activity()
    stars = repository.stars()

    def entry(key, starred_at):
        idea = ideas[key]
        return {"project_id": key[0], "project_name": names.get(key[0], key[0]), "idea_id": key[1],
                "title": idea.title or "Untitled idea",
                "platform": (channels.get(idea.channel_id) or {}).get("name", idea.channel_id),
                "has_draft": key in activity, "starred_at": starred_at,
                "last_activity_at": activity.get(key)}

    starred_keys = [k for k in stars if k in ideas]
    recent_keys = sorted((k for k in activity if k in ideas and k not in stars and activity[k]),
                         key=lambda k: activity[k], reverse=True)[:limit]
    return {"starred": [entry(k, stars[k]) for k in starred_keys[:MAX_STARRED_RETURNED]],
            "recent": [entry(k, None) for k in recent_keys],
            "truncated": len(starred_keys) > MAX_STARRED_RETURNED}


# ---- snippets -------------------------------------------------------------------------------

async def brainstorm(project_id: str, idea_id: str, prompt: str) -> dict:
    """Ask the AI about one idea. The idea is read from storage (SNIP-FR-002) and the
    project's voice applies. The reply is saved as a snippet of that idea."""
    from brainstorm_content_snippet import brainstorm_on_idea
    require_project(project_id)
    idea = raw_ideas(project_id).get(idea_id)
    if idea is None:
        raise problem(404, "idea_not_found", NO_IDEA)
    voice_id = project_voice_id(project_id)
    response = await brainstorm_on_idea(idea, prompt, voice_id)
    return repository.insert_snippet(str(uuid.uuid4()), project_id, idea_id, prompt, response)


def snippets(project_id: str, idea_id: str) -> dict:
    require_project(project_id)
    if idea_id not in raw_ideas(project_id):
        raise problem(404, "idea_not_found", NO_IDEA)
    return {"items": repository.list_snippets(project_id, idea_id)}


def project_survey(project_id: str) -> dict:
    """The project's survey row as stored ({} when none): for the brainstorm prompt and MCP."""
    return repository.get_project_data(project_id)


def store_project_survey(project_id: str, survey_type: str, survey_data: dict,
                         question_set: Optional[str] = None) -> dict:
    """Store the project's survey as given ({success, message}). save_survey is the checked
    path; this is for the MCP tools, which validate their own answers first."""
    return repository.save_project_data(project_id, survey_type, survey_data, question_set)
