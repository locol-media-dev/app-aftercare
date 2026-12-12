"""The AI call behind an idea's brainstorm snippets.

Storage moved to D2 campaigns in the v2 refactor's step 4 (domains/campaigns: the
idea_snippets table). The idea's fields come from what is stored, never from the client
(SNIP-FR-002, fixes L-04): campaigns.service.brainstorm reads the idea and passes it here.
"""
from typing import Optional

from llm import LLM
from voice_manager import compose_system_prompt, get_voice_prompt

SYSTEM_PROMPT = (
    "You are a creative marketing strategist helping brainstorm and develop campaign ideas. "
    "You will be given details about a campaign idea and a user prompt. "
    "Provide thoughtful, actionable, and creative brainstorming output."
)


async def brainstorm_on_idea(idea: dict, prompt: str, voice_id: Optional[str] = None) -> str:
    """One model call about one stored idea. Returns the reply text."""
    system_prompt = SYSTEM_PROMPT
    # A voice deleted since it was selected resolves to None and is simply skipped.
    voice_prompt = get_voice_prompt(voice_id) if voice_id else None
    if voice_prompt:
        system_prompt = compose_system_prompt(system_prompt, voice_prompt)

    idea_context = (
        f"Campaign Idea:\n"
        f"  Title: {idea.get('title', '')}\n"
        f"  Description: {idea.get('description', '')}\n"
        f"  Content Type: {idea.get('content_type', '')}\n"
        f"  Platform: {idea.get('platform', '')}\n"
        f"  Goal: {idea.get('goal', '')}\n\n"
    )

    from llm_selection import resolve_pipeline_llm_id
    llm = LLM(resolve_pipeline_llm_id(), system_prompt)
    result = await llm.invoke(idea_context + prompt)
    return result.output if hasattr(result, "output") else str(result)
