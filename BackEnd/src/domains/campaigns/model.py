"""D2 campaigns: the shapes and rules that need no database (04a §2.2).

A project's post ideas are one ordered list. Its first idea introduces the series
(BR-IDEA-01): role is derived from position every time the list changes, never stored
from a client. The list carries a version, bumped by every change to it, so a client
that edits from an older copy can be refused (If-Match, 412) instead of overwriting.
"""
import re
from dataclasses import dataclass, field
from typing import Optional

from fastapi import HTTPException

MAX_NAME_LENGTH = 120

# The field limits the MCP idea tools have always enforced (CORE-39).
IDEA_LIMITS = {"title": 200, "description": 2000, "content_type": 100, "goal": 500}

# A client may choose a new idea's id (the MCP tools and the benchmark do, to refer to it
# afterwards); anything else gets a uuid.
IDEA_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")

INTRODUCTION, POST = "introduction", "post"
GENERATED, MANUAL = "generated", "manual"


def problem(status: int, code: str, message: str, **extra) -> HTTPException:
    """An HTTPException that api_errors turns into problem+json with this code."""
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def role_for(position: int) -> str:
    return INTRODUCTION if position == 1 else POST


def clean_name(name: Optional[str]) -> str:
    """BR-CAMP-01: a project name is 1-120 characters after trimming."""
    name = (name or "").strip()
    if not 1 <= len(name) <= MAX_NAME_LENGTH:
        raise problem(422, "invalid_name",
                      f"Give the project a name of 1 to {MAX_NAME_LENGTH} characters.")
    return name


def clean_idea_fields(fields: dict, require_title: bool) -> dict:
    """Trimmed idea text fields. 422 listing every problem; nothing is saved."""
    problems, clean = [], {}
    for key, limit in IDEA_LIMITS.items():
        if fields.get(key) is None:
            continue
        value = str(fields[key]).strip()
        if key == "title" and not value:
            problems.append("title can't be empty.")
        elif len(value) > limit:
            problems.append(f"{key} must be at most {limit:,} characters.")
        clean[key] = value
    if require_title and "title" not in clean and not problems:
        problems.append("title can't be empty.")
    if problems:
        raise problem(422, "invalid_idea", "Nothing was saved. " + " ".join(problems))
    return clean


def parse_version(value) -> Optional[int]:
    """An If-Match value ("3", '"3"', 'W/"3"') or a body field, as an int. None when absent."""
    if value is None:
        return None
    text = str(value).strip()
    if text.startswith("W/"):
        text = text[2:]
    text = text.strip('"')
    if text in ("", "*"):
        return None
    try:
        return int(text)
    except ValueError:
        raise problem(422, "invalid_version", "If-Match must be the version the list was read at.")


@dataclass
class PostIdea:
    id: str
    project_id: str
    position: int
    title: str
    description: str = ""
    content_type: str = ""
    channel_id: str = ""
    goal: str = ""
    role: str = POST
    origin: str = MANUAL
    created_at: str = ""
    updated_at: str = ""
    extra: dict = field(default_factory=dict)
