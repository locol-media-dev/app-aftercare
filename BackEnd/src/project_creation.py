"""The Generated Story pre-fill for a project made from a story idea (CORE-38).

Creating the project itself moved to D2 campaigns in the v2 refactor's step 4
(domains/campaigns/service.create_project). What stays here is the pre-fill Web used
to do itself (survey.py create_story_project): q1 is every business-survey answer as
"Question: answer", q2 the story idea's angle and why it's relevant. So the web app and
an assistant fill a new project identically.
"""

from fastapi import HTTPException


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


def story_idea(story_idea_id: str) -> dict:
    from story_ideas import get_story_ideas
    for idea in get_story_ideas():
        if idea.get("id") == story_idea_id:
            return idea
    raise HTTPException(status_code=404, detail="No story idea with that id.")
