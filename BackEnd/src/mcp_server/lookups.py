"""Reads the MCP tools share: projects, ideas, drafts, survey answers, in plain shapes.

Everything here runs inside @user_tool, so get_db_connection() is the token user's own
file, and an id from another account simply doesn't exist. Every "not found" is one
of the fixed messages below, raised as a 404 HTTPException, which @user_tool passes
through to the assistant as written.

Survey values are stored in Streamlit's widget format ({value, timestamp} per field),
and a project survey's keys carry a `_<project_id>` suffix (Web projectSurvey.py
L190-207). flatten_* undo both, so an assistant sees question ids and values.
"""

import json
import sqlite3
from typing import Dict, List, Optional

from fastapi import HTTPException

from business_models import extract_survey_values
from db_manager import get_db_connection

NO_PROJECT = "No project with that id."
NO_IDEA = "No idea with that id."
NO_VOICE = "No voice with that id."
NO_STORY_IDEA = "No story idea with that id."

MAX_LIST = 200
MAX_DRAFT_CHARS = 50_000



def _rows(sql: str, params=()) -> List[sqlite3.Row]:
    conn = get_db_connection()
    try:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(sql, params)
        return cursor.fetchall()
    except sqlite3.OperationalError:
        # A table that doesn't exist yet: an account that never created one of these.
        return []
    finally:
        conn.close()


def capped(items: list, limit: int = MAX_LIST) -> Dict[str, object]:
    return {"items": items[:limit], "truncated": len(items) > limit}


# ---- projects --------------------------------------------------------------

def project_names() -> Dict[str, str]:
    return {row["id"]: row["name"] for row in _rows("SELECT id, name FROM projects ORDER BY create_datetime ASC")}


def require_project(project_id: str) -> str:
    """The project's name, or 404."""
    rows = _rows("SELECT name FROM projects WHERE id = ?", (project_id,))
    if not rows:
        raise HTTPException(status_code=404, detail=NO_PROJECT)
    return rows[0]["name"]


def flatten_project_survey(project_id: str, survey_data: dict) -> Dict[str, object]:
    suffix = f"_{project_id}"
    flat = extract_survey_values(survey_data or {})
    return {(key[: -len(suffix)] if key.endswith(suffix) else key): value for key, value in flat.items()}


# ---- ideas -----------------------------------------------------------------

def ideas(project_id: str) -> List[dict]:
    """The project's ideas in display order, as idea dicts with starred/has_draft added."""
    from project_brainstorming_ideas import get_project_brainstorm_ideas
    drafted = draft_activity(project_id)
    out = []
    for row in get_project_brainstorm_ideas(project_id):
        idea = dict(row["idea_data"])
        idea_id = row["id"]
        idea["id"] = idea_id
        last = drafted.get(idea_id)
        out.append({
            "idea_id": idea_id,
            "title": idea.get("title") or "",
            "description": idea.get("description") or "",
            "content_type": idea.get("content_type") or "",
            "platform": idea.get("platform") or "",
            "goal": idea.get("goal") or "",
            "starred": bool(idea.get("starred")),
            "has_draft": last is not None,
            "draft_updated_at": last,
        })
    for index, idea in enumerate(out):
        idea["position"] = index + 1
        idea["introduces_series"] = index == 0
    return out


def require_idea(project_id: str, idea_id: str) -> dict:
    require_project(project_id)
    for idea in ideas(project_id):
        if idea["idea_id"] == idea_id:
            return idea
    raise HTTPException(status_code=404, detail=NO_IDEA)


# ---- drafts ----------------------------------------------------------------
# D3 drafting owns drafts (domains/drafting, step 3). These keep the MCP tools' output
# shapes - version_id, saved_at, source labels - over its versions.

# How a version was made, in the words the MCP tools have always used (CORE-36).
SOURCE_LABELS = {
    "generated": "generated", "assistant_generated": "generated",
    "revised": "revised", "assistant_revised": "revised",
    "manual": "saved by hand", "assistant_saved": "saved by hand",
}


def draft_activity(project_id: str) -> Dict[str, str]:
    """{idea_id: time of its newest version} for one project."""
    from domains.drafting import public as drafting
    return {idea_id: v.created_at for idea_id, v in drafting.current_for_project(project_id).items()}


def _names(table: str) -> Dict[str, str]:
    # Fixed table names only (llms, prompts); never from input.
    return {row["id"]: row["name"] for row in _rows(f"SELECT id, name FROM {table}")}


def _render(html: str, fmt: str) -> Dict[str, object]:
    from html_markdown import html_to_markdown, html_to_text
    if fmt == "html":
        text = html or ""      # already restricted to the safe tag set when written
    elif fmt == "text":
        text = html_to_text(html)
    else:
        text = html_to_markdown(html)
    return {"text": text[:MAX_DRAFT_CHARS], "format": fmt, "truncated": len(text) > MAX_DRAFT_CHARS}


def draft_versions(project_id: str, idea_id: str, limit: int, fmt: str = "markdown") -> List[dict]:
    from domains.drafting import public as drafting
    versions, _ = drafting.history(project_id, idea_id, limit)
    llm_names, template_names = _names("llms"), _names("prompts")
    return [{
        "version_id": v.id,
        "saved_at": v.created_at,
        "source": SOURCE_LABELS.get(v.origin, "revised"),
        "origin": v.origin,
        "llm": llm_names.get(v.llm_id) if v.llm_id else None,
        "template": template_names.get(v.template_id) if v.template_id else None,
        # Never the prompt sent to the LLM: it carries the whole survey.
        **_render(v.html, fmt),
    } for v in versions]


def latest_draft(project_id: str, idea_id: str, fmt: str = "markdown") -> Optional[dict]:
    versions = draft_versions(project_id, idea_id, 1, fmt)
    return versions[0] if versions else None


# ---- business survey -------------------------------------------------------

def business_survey() -> Dict[str, object]:
    """{answers: {question_id: value}, last_updated} - empty answers when not started."""
    from business_survey import get_business_survey_data
    response = get_business_survey_data()
    if not response.success or not response.survey_data:
        return {"answers": {}, "raw": {}, "last_updated": None}
    raw = response.survey_data
    answers = {k: v for k, v in extract_survey_values(raw).items() if v not in (None, "", [])}
    return {"answers": answers, "raw": raw, "last_updated": response.last_updated}


def json_or_empty(value) -> dict:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
