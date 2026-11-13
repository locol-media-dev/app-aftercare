"""
Story creation agent — generates personal story ideas from survey skills and hobbies
"""
import json
import re
import uuid
from llm import LLM
from story_creation_models import StoryCreationRequest
from story_ideas import save_story_idea

def story_creation_agent_create(llm_name):
    """Build a story-creation agent for the calling request.

    Request-scoped on purpose - see content_agent_create() in rag_run.py."""
    system_prompt = "Please create output as a json array list named story_ideas"
    return LLM(llm_name, system_prompt, tools=[])


def _create_story_prompt(request: StoryCreationRequest) -> str:
    survey = request.business_survey
    parts = []

    for key in ['business_name', 'target_audience', 'industry']:
        if survey.get(key):
            parts.append(f"{key.replace('_', ' ').title()}: {survey[key]}")

    for key in ['professional_expertise', 'years_experience', 'technical_skills',
                'credentials', 'problems_solved', 'unique_approach', 'industry_mistakes']:
        if survey.get(key):
            parts.append(f"{key.replace('_', ' ').title()}: {survey[key]}")

    for key in ['personal_hobbies', 'active_hobbies', 'creative_hobbies',
                'learning_interests', 'hobby_communities', 'hobbies_and_business', 'audience_overlap']:
        if survey.get(key):
            parts.append(f"{key.replace('_', ' ').title()}: {survey[key]}")

    context = "\n".join(parts)

    # Channel-neutral (CORE-27): the series is planned for whichever channels this
    # user has enabled, named from their own channel rows.
    from channels import list_enabled
    channel_names = [c["name"] for c in list_enabled()]
    channels_text = ", ".join(channel_names) if channel_names else "the channels the owner uses"
    channel_rule = (f"Each topic's channel must be exactly one of: {', '.join(channel_names)}."
                    if channel_names else "")

    return f"""
Based on the following personal background, generate story ideas the business owner could share with their target audience:

{context}

Generate a diverse 3-5 set of personal story ideas that blend the owner's professional expertise and hobbies.
Each story should feel authentic and create a genuine connection with the target audience.
Mix skill-based stories (lessons learned, mistakes made, client wins, unique approaches) with hobby-based stories (what hobbies taught them about business, crossover insights, unexpected parallels).

Each story will become a series of posts on {channels_text}.

Return as JSON with key "story_ideas", where each item includes:
- title: compelling story headline
- story_angle: how to frame it as a personal narrative
- why_relevant: why the target audience will care
- post_topics: a list of 3 specific post topic ideas that break this story into a series.
- for each topic: topic_title, relevance_to_story, channel (where it fits best), and communities (a list of groups, forums or audiences on that channel that might be interested).
{channel_rule}
- source: skill or hobby
- target_emotion: Inspire / Educate / Entertain
"""


async def story_creation_agent_invoke(request: StoryCreationRequest):
    # Runs on the LLM the user chose for generation (CORE-23), resolved against the
    # requesting user's own llms table.
    from llm_selection import resolve_pipeline_llm_id
    story_creation_agent = story_creation_agent_create(resolve_pipeline_llm_id())

    prompt = _create_story_prompt(request)
    result = await story_creation_agent.invoke(prompt)
    llm_data = result.output if hasattr(result, 'output') else {}

    try:
        output_str = llm_data.replace('\n', '').replace('\r', '')
        json_match = re.search(r'\{.*"story_ideas".*\}', output_str)
        if json_match:
            llm_data = json.loads(json_match.group())
    except (json.JSONDecodeError, AttributeError):
        pass

    if isinstance(llm_data, dict) and 'story_ideas' in llm_data:
        delete_story_ideas_on_regenerate()
        for idea in llm_data['story_ideas']:
            idea_id = str(uuid.uuid4())
            idea['id'] = idea_id
            save_story_idea(idea_id, idea)

    return llm_data


def delete_story_ideas_on_regenerate():
    from story_ideas import delete_story_ideas
    delete_story_ideas()
