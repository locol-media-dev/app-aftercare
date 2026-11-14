"""Creating a campaign project: one row added, never the list rewritten (CORE-38).

Web used to create a project by sending its whole in-session project list to
/api/persist-projects, which deletes every row and re-inserts the list
(persist_data.replace_dropdown_values). Two clients - two tabs, or the web app and an
assistant - would each delete the other's new projects. create_project() inserts one
row and touches no other; POST /api/projects serves it to Web, and the MCP
create_project tool calls it directly. /api/persist-projects remains for renames and is
last-writer-wins.

It also owns the Generated Story pre-fill that Web did itself (survey.py
create_story_project): q1 is every business-survey answer as "Question: answer",
q2 the story idea's angle and why it's relevant. Moving it here means the web app and an
assistant fill a new project identically.
"""

import sqlite3
import uuid
from datetime import datetime
from typing import Dict, Optional

from fastapi import HTTPException

from db_manager import get_db_connection
from sql_identifiers import quote_identifier

GENERATED_STORY = "Generated Story"
MAX_NAME_LENGTH = 120


def add_project(project_id: str, name: str) -> Dict[str, str]:
    """Insert one project row. Never deletes or rewrites any other."""
    from persist_data import _create_table_if_not_exists
    now = datetime.now().isoformat()
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        _create_table_if_not_exists(cursor, "projects")
        cursor.execute(
            f"INSERT INTO {quote_identifier('projects')} "
            "(id, name, parent, create_datetime, replace_datetime) VALUES (?, ?, NULL, ?, ?)",
            (project_id, name, now, now),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="A project with that id already exists.")
    finally:
        conn.close()
    return {"id": project_id, "name": name, "parent": None,
            "create_datetime": now, "replace_datetime": now}


def business_summary(answers: dict) -> str:
    """Every business-survey answer as "Question: answer", blank-line separated (Web's rule)."""
    try:
        import question_sets
        business = question_sets.business_set()
        labels = {q.id: q.question for page in business.pages for q in page.questions}
    except (OSError, ValueError):
        labels = {}
    lines = []
    for key, value in answers.items():
        if isinstance(value, dict):
            value = value.get("value", "")
        if not value:
            continue
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value)
        label = labels.get(key, key.replace("_", " ").title())
        lines.append(f"{label}: {value}")
    return "\n\n".join(lines)


def story_prefill(story_idea: dict, business_answers: dict) -> dict:
    """The Generated Story survey for a project made from `story_idea`."""
    skill_content = "\n\n".join(filter(None, [story_idea.get("story_angle", ""),
                                              story_idea.get("why_relevant", "")]))
    return {"q1": {"value": business_summary(business_answers)}, "q2": {"value": skill_content}}


def _story_idea(story_idea_id: str) -> dict:
    from story_ideas import get_story_ideas
    for idea in get_story_ideas():
        if idea.get("id") == story_idea_id:
            return idea
    raise HTTPException(status_code=404, detail="No story idea with that id.")


def create_project(name: Optional[str], question_set: str,
                   story_idea_id: Optional[str] = None) -> Dict[str, object]:
    """Add a project with its question set, pre-filled when made from a story idea.

    The name defaults to the story idea's title. A duplicate name is allowed, as in the
    UI, and reported back so the caller can mention it.
    """
    import question_sets
    from persist_data import save_project_data

    qset = question_sets.load_set(question_set)  # 404 for an unknown set
    story = _story_idea(story_idea_id) if story_idea_id else None
    name = (name or (story or {}).get("title") or "").strip()
    if not 1 <= len(name) <= MAX_NAME_LENGTH:
        raise HTTPException(status_code=400,
                            detail=f"Give the project a name of 1 to {MAX_NAME_LENGTH} characters.")

    from buttons_handler import get_projects
    duplicate = any((p.get("name") or "").strip().lower() == name.lower() for p in get_projects())

    survey_data = {}
    if story is not None and qset.name == GENERATED_STORY:
        from business_survey import get_business_survey_data
        response = get_business_survey_data()
        answers = (response.survey_data or {}) if response.success else {}
        survey_data = story_prefill(story, answers)

    project_id = str(uuid.uuid4())
    item = add_project(project_id, name)
    result = save_project_data(project_id, "project_survey", survey_data, qset.name)
    if not result.get("success"):
        raise RuntimeError("project survey save failed")
    return {**item, "question_set": qset.name, "prefilled": bool(survey_data),
            "duplicate_name": duplicate}
