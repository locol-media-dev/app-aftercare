"""Voice tools (CORE-41; skill 2 in CORE-33).

An assistant often already has the user's writing in the conversation, so this is the
most natural way in. Thin wrappers over CORE-31's analyser and voice_manager: the same
length limits and messages, the same prompt-injection fencing of the samples, and the
samples are never stored or logged. Deleting voices stays in the web app.
"""

from typing import Optional

from fastapi import HTTPException

import mcp_flags
from mcp_server.context import user_tool

MAX_VOICE_NAME = 80
MAX_VOICE_PROMPT = 5000


def _check(name, prompt):
    if name is not None and not (1 <= len(name.strip()) <= MAX_VOICE_NAME):
        raise HTTPException(status_code=400, detail=f"Give the voice a name of 1 to {MAX_VOICE_NAME} characters.")
    if prompt is not None and not (1 <= len(prompt.strip()) <= MAX_VOICE_PROMPT):
        raise HTTPException(status_code=400,
                            detail=f"The voice prompt must be 1 to {MAX_VOICE_PROMPT} characters.")


@user_tool(scope="generate", story="CORE-41", llm_limit=("main._find_your_voice", mcp_flags.llm_rate_limit),
           title="Analyse writing samples",
           description="""
Turn a few things the user wrote into a voice prompt that drafts can be written in. Pass
2-5 posts, emails or articles, separated by blank lines: 300 to 20,000 characters in all.
Use only text the user wrote themselves. Saves nothing: show the result, and call
save_voice if they want to keep it. Uses AI credit (one call).
""")
async def analyse_writing_samples(samples: str) -> dict:
    from find_your_voice import FindYourVoiceRequest, find_your_voice_invoke, validate_samples
    problem = validate_samples(samples)
    if problem:
        # The same message the web app shows, and no LLM call.
        raise HTTPException(status_code=400, detail=problem)
    result = await find_your_voice_invoke(FindYourVoiceRequest(samples=samples))
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return {"suggested_name": "My voice", "voice_prompt": result.get("voice_prompt", "")}


@user_tool(scope="write", story="CORE-41", title="Save a voice",
           description="""
Save a voice the user wants to keep: a name and the voice prompt (for example from
analyse_writing_samples). Returns its voice_id. Use set_project_voice to write a
campaign in it.
""")
def save_voice(name: str, prompt: str) -> dict:
    from voice_manager import SaveVoiceRequest, save_voice as save
    _check(name, prompt)
    result = save(SaveVoiceRequest(name=name.strip(), voice_prompt=prompt.strip()))
    if not result.get("success"):
        raise RuntimeError("voice save failed")
    return {"voice_id": result["id"], "name": name.strip()}


@user_tool(scope="write", story="CORE-41", idempotent=True, title="Update a voice",
           description="Change a saved voice's name, its prompt, or both. Leave out what stays the same.")
def update_voice(voice_id: str, name: Optional[str] = None, prompt: Optional[str] = None) -> dict:
    from voice_manager import UpdateVoiceRequest, get_voices, update_voice as update
    _check(name, prompt)
    current = next((v for v in get_voices() if v["id"] == voice_id), None)
    if current is None:
        raise HTTPException(status_code=404, detail="No voice with that id.")
    new_name = name.strip() if name is not None else current["name"]
    new_prompt = prompt.strip() if prompt is not None else current["voice_prompt"]
    result = update(voice_id, UpdateVoiceRequest(name=new_name, voice_prompt=new_prompt))
    if not result.get("success"):
        raise HTTPException(status_code=404, detail="No voice with that id.")
    return {"voice_id": voice_id, "name": new_name}
