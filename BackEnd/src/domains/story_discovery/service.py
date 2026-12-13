"""D1 story discovery: the business profile and story ideas (04a §2.1).

- **Answers are validated and merged** (BIZ-FR-002, fixes L-17). A save names only the
  answers it changes; each must be a question in the business questionnaire with a value
  of the right kind, or the whole save is refused with every problem listed. None (or a
  blank) clears an answer. Web and the MCP tools save the same way.
- **Saves from an old copy are refused** (BIZ-FR-003): If-Match carries the version the
  client loaded; 412 when another save happened since.
- **The AI sees every answer, labelled by the questionnaire** (fixes L-05). The prompts
  read profile_summary(): each answered question's llm_prompt (else its text) and the
  answer, in questionnaire order. No question id is written into a prompt builder.
- **Story generation takes no survey from the client** (fixes L-04, L-14). It reads the
  stored profile, needs it complete (BR-BIZ-03, 422 profile_incomplete) and needs
  confirm_replace when a set exists (BR-STORY-04, 409 confirm_required), and replaces
  the set in one transaction only once the reply parsed.
"""
import uuid
from typing import Dict, List, Optional

from domains.story_discovery import repository
from domains.story_discovery.model import (PROFILE_INCOMPLETE, is_blank, parse_version, problem,
                                           story_from_reply)


def _publish(event: str, model_name: str, **fields) -> None:
    """Tell plugins, ids only, once the user's file has committed (plugins/outbox.py
    publish(): never raises, nothing at all with plugins off). Contract 2.2."""
    from db_manager import get_current_user
    from plugins import events, outbox
    outbox.publish(event, getattr(events, model_name)(user_id=get_current_user(), **fields))


def _questionnaire():
    import question_sets
    return question_sets.business_set()


def _completeness(answers: dict) -> dict:
    import question_sets
    qset = _questionnaire()
    missing = question_sets.unanswered(qset, answers)
    total = sum(len(p.questions) for p in qset.pages)
    answered = sum(1 for p in qset.pages for q in p.questions if not is_blank(answers.get(q.id)))
    return {"complete": not missing, "answered": answered, "questions": total,
            "required_unanswered": missing}


def _profile(answers: dict, version: int, updated_at: Optional[str]) -> dict:
    return {"answers": answers, "completeness": _completeness(answers), "version": version,
            "updated_at": updated_at}


def get_profile() -> dict:
    """{answers, completeness, version, updated_at}. Empty answers at version 0 if never saved."""
    return _profile(*repository.get_profile())


def answers() -> Dict[str, object]:
    return repository.get_profile()[0]


def is_complete() -> bool:
    return _completeness(answers())["complete"]


def questionnaire() -> dict:
    """The business questions page by page, each with the user's answer, and what's
    still required (MCP get_business_survey_questions, GET /api/v2/questionnaires/business)."""
    import question_sets
    stored = answers()
    qset = _questionnaire()
    return {"pages": question_sets.pages_with_answers(qset, stored),
            "still_unanswered": question_sets.unanswered(qset, stored)}


def _is_placeholder(question, value) -> bool:
    import question_sets
    return (question.type == "select" and isinstance(value, str) and value in question.options
            and question_sets.is_blank(value))


def save_answers(changes: dict, expected_version=None, page: Optional[int] = None) -> dict:
    """Validate `changes` ({question_id: value | None}) and merge them in. 422
    invalid_answers listing every problem (nothing saved); 412 version_mismatch when
    expected_version (an int or an If-Match value) isn't the stored version."""
    import question_sets
    expected = parse_version(expected_version) if not isinstance(expected_version, int) else expected_version
    qset = _questionnaire()
    if not isinstance(changes, dict) or not changes:
        raise problem(422, "invalid_answers", "Give at least one answer, as {question_id: value}.")
    # A blank clears an answer; so does a select's placeholder option ("Select Industry"),
    # which is what Web's form holds for a select nobody has answered.
    to_clear = {qid for qid, value in changes.items()
                if qset.question(qid) and (is_blank(value) or _is_placeholder(qset.question(qid), value))}
    to_check = {qid: value for qid, value in changes.items() if qid not in to_clear}
    clean, problems = question_sets.validate(qset, to_check) if to_check else ({}, [])
    if page is not None:
        if not 1 <= page <= len(qset.pages):
            problems.append(f"page must be 1 to {len(qset.pages)}.")
        else:
            on_page = {q.id for q in qset.pages[page - 1].questions}
            problems.extend(f"'{qid}' isn't on page {page}." for qid in sorted(changes)
                            if qid not in on_page and qset.question(qid))
    if problems:
        raise problem(422, "invalid_answers", "Nothing was saved. " + " ".join(problems),
                      problems=problems)
    merged = {**clean, **{qid: None for qid in to_clear}}
    stored, version, updated_at = repository.save_profile(merged, expected)
    _publish("profile.saved", "ProfileSaved", version=version)
    return {**_profile(stored, version, updated_at), "saved": sorted(merged)}


def profile_summary() -> List[dict]:
    """Every answered question as {question_id, label, value}, in questionnaire order: the
    label is the question's llm_prompt, else its text. Lists are joined with ", ".
    Answers to questions no longer in the questionnaire are left out."""
    stored = answers()
    out = []
    for page in _questionnaire().pages:
        for q in page.questions:
            value = stored.get(q.id)
            if is_blank(value):
                continue
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            out.append({"question_id": q.id, "label": q.llm_prompt or q.question, "value": str(value)})
    return out


def profile_summary_text() -> str:
    """profile_summary() as "Label: answer" lines, for an AI prompt or a survey pre-fill."""
    return "\n\n".join(f"{line['label']}: {line['value']}" for line in profile_summary())


# ---- stories -----------------------------------------------------------------

def list_stories() -> dict:
    """{items, set_id, generated_at}: the current set, in order."""
    stories = repository.list_stories()
    return {"items": [s.as_dict() for s in stories],
            "set_id": stories[0].set_id if stories else None,
            "generated_at": stories[0].created_at if stories else None}


def get_story(story_id: str) -> dict:
    story = repository.get_story(story_id)
    if story is None:
        raise problem(404, "story_not_found", "No story idea with that id.")
    return story.as_dict()


async def generate_stories(confirm_replace: bool = False) -> dict:
    """Generate a new story set from the stored profile (one AI call). See the module notes."""
    from story_creation_agent import generate_story_ideas

    existing = repository.list_stories()
    if existing and not confirm_replace:
        raise problem(409, "confirm_required",
                      f"You already have {len(existing)} story ideas. Generating again replaces all "
                      f"of them. Ask the user, then call again with confirm_replace: true.",
                      count=len(existing))
    completeness = _completeness(answers())
    if not completeness["complete"]:
        pages = "; ".join(f"{title}: {', '.join(qs)}"
                          for title, qs in completeness["required_unanswered"].items())
        raise problem(422, PROFILE_INCOMPLETE,
                      f"Finish the business survey first. These pages still have unanswered "
                      f"questions: {pages}", required_unanswered=completeness["required_unanswered"])

    reply = await generate_story_ideas(profile_summary_text())
    set_id, stamp = str(uuid.uuid4()), repository.now()
    stories = []
    for item in reply or []:
        story = story_from_reply(item, str(uuid.uuid4()), set_id, len(stories) + 1, stamp)
        if story is not None:
            stories.append(story)
    if not stories:
        raise problem(422, "unreadable_reply",
                      "The AI's reply couldn't be read as story ideas, so nothing changed. Try again.")
    repository.replace_stories(stories)
    _publish("stories.generated", "StoriesGenerated", set_id=set_id, story_ids=[st.id for st in stories])
    return {**list_stories(), "llm_calls_made": 1}
