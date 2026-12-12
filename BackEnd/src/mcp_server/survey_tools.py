"""Business survey and story idea tools (CORE-37; skills 3 and 4 in CORE-33).

The assistant interviews the user for the business survey and saves answers as it
goes; then generates story ideas from what was saved. Both go through D1 story
discovery (domains/story_discovery, step 5), the same functions /api/v2/profile and
/api/v2/stories call:

- **Answers merge.** Only the answers given change; each is validated against the
  questionnaire, and any problem means nothing is saved.
- **Story ideas come from the stored profile.** The client sends no survey data, and
  generating again - which replaces every story idea - needs confirm_replace.
"""

from typing import Any, Dict, Optional

import mcp_flags
from mcp_server.context import user_tool


@user_tool(scope="read", read_only=True, idempotent=True, story="CORE-37",
           description="""
The business survey's questions, page by page (4 pages), with each question's id, text,
help, type, options and whether it's required, plus the user's current answer. Ask the
user these questions in their own words, one page at a time.
""")
def get_business_survey_questions() -> dict:
    from domains.story_discovery.public import questionnaire
    return questionnaire()


@user_tool(scope="write", idempotent=True, story="CORE-37", title="Save business survey answers",
           description="""
Save some of the user's business survey answers, as {question_id: value}. Merges into
what's saved; other answers stay as they were. Use the user's own words and don't
invent details about their business; ask if unsure. Select questions take one of their
options exactly; multiselect questions take a list of options. If any answer is wrong
nothing is saved and the problems are listed. Returns what's still unanswered.
""")
def save_business_survey_answers(answers: Dict[str, Any], page: Optional[int] = None) -> dict:
    from domains.story_discovery.public import save_answers
    result = save_answers(answers, None, page)
    return {"saved": result["saved"],
            "still_unanswered": result["completeness"]["required_unanswered"]}


@user_tool(scope="generate", story="CORE-37", title="Generate story ideas",
           llm_limit=("api.v2.story_discovery.generate_stories", mcp_flags.llm_rate_limit),
           description="""
Generate 3-5 personal story ideas from the saved business survey. This REPLACES all of
the user's current story ideas: if they have some, it refuses until you ask the user
and call again with confirm_replace: true. The survey must be complete first. Uses AI
credit (one call).
""")
async def generate_story_ideas(confirm_replace: bool = False) -> dict:
    from domains.story_discovery.public import generate_stories
    from mcp_server.read_tools import story_ideas

    result = await generate_stories(confirm_replace)
    return {"story_ideas": story_ideas(), "llm_calls_made": result["llm_calls_made"]}
