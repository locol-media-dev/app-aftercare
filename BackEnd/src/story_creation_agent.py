"""The story-ideas model call (D1, 04a §2.1). It writes the prompt and parses the reply;
domains/story_discovery decides when to call it and stores what comes back.

The prompt is built from the profile summary (every answered business question, labelled
by the questionnaire), not from a fixed list of question ids (fixes L-05), and from the
user's own enabled channels (CORE-27).
"""
import json
import re
from typing import List, Optional

from llm import LLM


def story_creation_agent_create(llm_name):
    """Build a story-creation agent for the calling request.

    Request-scoped on purpose - see content_agent_create() in rag_run.py."""
    system_prompt = "Please create output as a json array list named story_ideas"
    return LLM(llm_name, system_prompt, tools=[])


def build_story_prompt(profile_text: str) -> str:
    # Channel-neutral (CORE-27): the series is planned for whichever channels this
    # user has enabled, named from their own channel rows.
    from channels import list_enabled
    channel_names = [c["name"] for c in list_enabled()]
    channels_text = ", ".join(channel_names) if channel_names else "the channels the owner uses"
    channel_rule = (f"Each topic's channel must be exactly one of: {', '.join(channel_names)}."
                    if channel_names else "")

    return f"""
Based on the following personal background, generate story ideas the business owner could share with their target audience:

{profile_text}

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


def parse_story_reply(output) -> Optional[List[dict]]:
    """The story_ideas list from a model reply, or None when it can't be read."""
    data = output
    if isinstance(output, str):
        try:
            flat = output.replace('\n', '').replace('\r', '')
            match = re.search(r'\{.*"story_ideas".*\}', flat)
            data = json.loads(match.group()) if match else None
        except (json.JSONDecodeError, AttributeError):
            data = None
    if isinstance(data, dict) and isinstance(data.get("story_ideas"), list):
        return data["story_ideas"]
    return None


async def generate_story_ideas(profile_text: str) -> Optional[List[dict]]:
    """One model call on the LLM the user chose for generation (CORE-23). Saves nothing."""
    from llm_selection import resolve_pipeline_llm_id
    agent = story_creation_agent_create(resolve_pipeline_llm_id())
    result = await agent.invoke(build_story_prompt(profile_text))
    return parse_story_reply(result.output if hasattr(result, 'output') else None)
