"""Business survey and story idea tools (CORE-37; skills 3 and 4 in CORE-33).

The assistant interviews the user for the business survey and saves answers as it
goes; then generates story ideas from what was saved. Two things are different from the
REST routes on purpose:

- **Answers merge.** save_business_survey_data replaces the whole survey (the web form
  always sends every page). Here the stored survey is read, the new answers validated
  against the question set and merged in, and the whole thing saved, so one page's
  answers never wipe another's. The business survey is stored as plain values
  (extract_survey_values runs on save), so plain values are what's merged.
- **Story ideas come from the stored survey.** The client sends no survey data, and
  generating again - which replaces every story idea, as it does in the UI - needs
  confirm_replace.
"""

from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import HTTPException

import mcp_flags
from mcp_server import lookups
from mcp_server.context import user_tool


@user_tool(scope="read", read_only=True, idempotent=True, story="CORE-37",
           description="""
The business survey's questions, page by page (4 pages), with each question's id, text,
help, type, options and whether it's required, plus the user's current answer. Ask the
user these questions in their own words, one page at a time.
""")
def get_business_survey_questions() -> dict:
    import question_sets
    answers = lookups.business_survey()["answers"]
    qset = question_sets.business_set()
    return {"pages": question_sets.pages_with_answers(qset, answers),
            "still_unanswered": question_sets.unanswered(qset, answers)}


@user_tool(scope="write", idempotent=True, story="CORE-37", title="Save business survey answers",
           description="""
Save some of the user's business survey answers, as {question_id: value}. Merges into
what's saved; other answers stay as they were. Use the user's own words and don't
invent details about their business; ask if unsure. Select questions take one of their
options exactly; multiselect questions take a list of options. If any answer is wrong
nothing is saved and the problems are listed. Returns what's still unanswered.
""")
def save_business_survey_answers(answers: Dict[str, Any], page: Optional[int] = None) -> dict:
    import question_sets
    from business_models import SaveBusinessSurveyRequest
    from business_survey import save_business_survey_data

    qset = question_sets.business_set()
    clean, problems = question_sets.validate(qset, answers)
    if page is not None:
        if not 1 <= page <= len(qset.pages):
            problems.append(f"page must be 1 to {len(qset.pages)}.")
        else:
            on_page = {q.id for q in qset.pages[page - 1].questions}
            problems.extend(f"'{qid}' isn't on page {page}." for qid in clean if qid not in on_page)
    if problems:
        raise HTTPException(status_code=400, detail="Nothing was saved. " + " ".join(problems))

    merged = dict(lookups.business_survey()["raw"])
    merged.update(clean)
    result = save_business_survey_data(SaveBusinessSurveyRequest(
        survey_data=merged, timestamp=datetime.now().isoformat()))
    if not result.success:
        raise RuntimeError("business survey save failed")
    saved = lookups.business_survey()["answers"]
    return {"saved": sorted(clean), "still_unanswered": question_sets.unanswered(qset, saved)}


@user_tool(scope="generate", story="CORE-37", title="Generate story ideas",
           llm_limit=("main._invoke_story_creation_agent", mcp_flags.llm_rate_limit),
           description="""
Generate 3-5 personal story ideas from the saved business survey. This REPLACES all of
the user's current story ideas: if they have some, it refuses until you ask the user
and call again with confirm_replace: true. The survey must be complete first. Uses AI
credit (one call).
""")
async def generate_story_ideas(confirm_replace: bool = False) -> dict:
    import question_sets
    from mcp_server.read_tools import story_ideas
    from story_creation_agent import story_creation_agent_invoke
    from story_creation_models import StoryCreationRequest

    existing = story_ideas()
    if existing and not confirm_replace:
        raise HTTPException(status_code=409, detail=(
            f"You already have {len(existing)} story ideas. Generating again replaces all of "
            f"them. Ask the user, then call again with confirm_replace: true."))
    answers = lookups.business_survey()["answers"]
    missing = question_sets.business_unanswered(answers)
    if missing:
        pages = "; ".join(f"{title}: {', '.join(qs)}" for title, qs in missing.items())
        raise HTTPException(status_code=400, detail=(
            f"Finish the business survey first. These pages still have unanswered "
            f"questions: {pages}"))

    # story_creation_agent_invoke only deletes the old ideas once the reply parsed as
    # new ones, so a failed or unreadable reply leaves them in place.
    result = await story_creation_agent_invoke(StoryCreationRequest(business_survey=answers))
    if not (isinstance(result, dict) and result.get("story_ideas")):
        raise HTTPException(status_code=422, detail=(
            "The AI's reply couldn't be read as story ideas, so nothing changed. Try again."))
    return {"story_ideas": story_ideas(), "llm_calls_made": 1}
