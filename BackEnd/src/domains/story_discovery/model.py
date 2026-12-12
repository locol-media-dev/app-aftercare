"""D1 story discovery: the shapes and rules that need no database (04a §2.1).

The business profile is the user's answers to the business questionnaire, held as
canonical answers: {question_id: str | list}. A blank answer is not stored, so "absent"
and "unanswered" are the same thing. The profile carries a version, bumped by every
save, so a client saving from an older copy is refused (If-Match, 412) instead of
overwriting answers saved since it loaded.
"""
from dataclasses import dataclass, field
from typing import List, Optional

from fastapi import HTTPException

PROFILE_INCOMPLETE = "profile_incomplete"


def problem(status: int, code: str, message: str, **extra) -> HTTPException:
    """An HTTPException that api_errors turns into problem+json with this code."""
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def parse_version(value) -> Optional[int]:
    """An If-Match value ("3", '"3"', 'W/"3"'), as an int. None when absent or "*"."""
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
        raise problem(422, "invalid_version", "If-Match must be the version the profile was read at.")


def is_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return not value
    return False


@dataclass
class Story:
    id: str
    set_id: str
    position: int
    title: str
    angle: str = ""
    why_relevant: str = ""
    topics: List = field(default_factory=list)
    emotion: str = ""
    source: str = ""
    created_at: str = ""

    def as_dict(self) -> dict:
        """The story shape Web and the MCP tools have always shown (story_angle,
        post_topics, target_emotion), plus its id, set and position."""
        return {"id": self.id, "set_id": self.set_id, "position": self.position,
                "title": self.title, "story_angle": self.angle,
                "why_relevant": self.why_relevant, "post_topics": self.topics,
                "target_emotion": self.emotion, "source": self.source,
                "created_at": self.created_at}


def story_from_reply(item: dict, story_id: str, set_id: str, position: int, created_at: str
                     ) -> Optional[Story]:
    """One story from the model's reply, or None when it has no title. Model output is
    untrusted (CLAUDE.md §4.6): only the expected keys are kept, each as text, and the
    topics only as a list."""
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or "").strip()
    if not title:
        return None
    topics = item.get("post_topics")
    return Story(id=story_id, set_id=set_id, position=position, title=title[:300],
                 angle=str(item.get("story_angle") or "")[:4000],
                 why_relevant=str(item.get("why_relevant") or "")[:4000],
                 topics=topics if isinstance(topics, list) else [],
                 emotion=str(item.get("target_emotion") or "")[:100],
                 source=str(item.get("source") or "")[:100], created_at=created_at)
