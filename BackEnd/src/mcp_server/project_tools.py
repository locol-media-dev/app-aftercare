"""Campaign project tools (CORE-38; skill 5 in CORE-33).

A story idea becomes a campaign project, and the assistant works through its survey
with the user. create_project goes through D2 campaigns' create_project - the same
function behind POST /api/v2/projects - so it adds one project without rewriting the
list, and pre-fills Generated Story exactly as the web app does.

Project survey answers are stored the way Web's 💾 Save Page stores them: keyed by
question id (Web strips its widget suffix before saving), each value wrapped as
{"value": ...}. save_project_data replaces the whole survey, so answers are merged into
what's stored first.
"""

from typing import Any, Dict, Optional

from fastapi import HTTPException

from mcp_server import lookups
from mcp_server.context import user_tool

DEFAULT_SET = "Default Question Set"  # Web's fallback for a project with no set recorded


def _project_set(project_id: str):
    import question_sets
    from domains.campaigns.public import project_survey as get_project_data
    lookups.require_project(project_id)
    data = get_project_data(project_id) or {}
    name = data.get("question_set") or DEFAULT_SET
    return question_sets.load_set(name), data


@user_tool(scope="read", read_only=True, idempotent=True, story="CORE-38",
           description="""
The question sets a new campaign project can use, with what each is for. "Generated
Story" is the usual choice for a project made from a story idea: it is pre-filled.
""")
def list_question_sets() -> dict:
    import question_sets
    return {"items": [{"name": s["name"], "description": s["description"]}
                      for s in question_sets.list_sets()]}


@user_tool(scope="write", story="CORE-38", title="Create a campaign project",
           description="""
Create a campaign project. Usually from a story idea (story_idea_id), with the
"Generated Story" question set, which pre-fills its survey from the business survey and
the idea; the name defaults to the idea's title. The question set can't be changed
later. Returns the new project_id. Adds one project and changes no other.
""")
def create_project(question_set: str = "Generated Story", story_idea_id: Optional[str] = None,
                   name: Optional[str] = None) -> dict:
    from domains.campaigns.public import create_project as create
    created = create(name, question_set, story_idea_id)
    result = {"project_id": created["id"], "name": created["name"],
              "question_set": created["question_set"], "prefilled": created["prefilled"]}
    if created["duplicate_name"]:
        result["note"] = "You already had a project with this name; both are kept."
    return result


@user_tool(scope="read", read_only=True, idempotent=True, story="CORE-38",
           description="""
A project's survey questions, page by page, with the current answers and what's still
unanswered. A question of type "channels" takes a list of the user's enabled channel
names.
""")
def get_project_survey_questions(project_id: str) -> dict:
    import question_sets
    qset, data = _project_set(project_id)
    answers = lookups.flatten_project_survey(project_id, data.get("survey_data") or {})
    return {"project_id": project_id, "question_set": qset.name,
            "pages": question_sets.pages_with_answers(qset, answers),
            "still_unanswered": question_sets.unanswered(qset, answers)}


@user_tool(scope="write", idempotent=True, story="CORE-38", title="Save project survey answers",
           description="""
Save some of a project's survey answers, as {question_id: value}. Merges into what's
saved. Use the user's own words. A channels question takes a list of the user's enabled
channel names. If any answer is wrong nothing is saved and the problems are listed.
""")
def save_project_survey_answers(project_id: str, answers: Dict[str, Any]) -> dict:
    import question_sets
    from channels import list_enabled
    from domains.campaigns.public import store_project_survey as save_project_data

    qset, data = _project_set(project_id)
    clean, problems = question_sets.validate(qset, answers, [c["name"] for c in list_enabled()])
    if problems:
        raise HTTPException(status_code=400, detail="Nothing was saved. " + " ".join(problems))

    stored = dict(data.get("survey_data") or {})
    suffix = f"_{project_id}"
    for qid, value in clean.items():
        stored.pop(qid + suffix, None)  # an older, suffixed copy of the same answer
        stored[qid] = {"value": value}
    result = save_project_data(project_id, "project_survey", stored, qset.name)
    if not result.get("success"):
        raise RuntimeError("project survey save failed")
    answers_now = lookups.flatten_project_survey(project_id, stored)
    return {"saved": sorted(clean), "still_unanswered": question_sets.unanswered(qset, answers_now)}


@user_tool(scope="write", idempotent=True, story="CORE-38", title="Set the project voice",
           description="""
Choose the saved voice a project's drafts are written in, or pass voice_id null to go
back to the house style. See list_voices.
""")
def set_project_voice(project_id: str, voice_id: Optional[str] = None) -> dict:
    from domains.campaigns.public import project_voice, update_project
    from domains.voice.public import get_or_none
    lookups.require_project(project_id)
    if voice_id is not None and get_or_none(voice_id) is None:
        raise HTTPException(status_code=404, detail=lookups.NO_VOICE)
    update_project(project_id, voice_id=voice_id, set_voice=True)
    voice = project_voice(project_id)
    return {"project_id": project_id, "voice": voice["name"] if voice else None}
