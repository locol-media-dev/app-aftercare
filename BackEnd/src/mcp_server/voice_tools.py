"""Voice tools (CORE-41; skill 2 in CORE-33).

An assistant often already has the user's writing in the conversation, so this is the
most natural way in. Thin wrappers over D5 voice (domains/voice, step 6), the same
functions /api/v2/voices calls: the same length limits and messages, the same
prompt-injection fencing of the samples, and the samples are never stored or logged.
Deleting voices stays in the web app.
"""

from typing import Optional

import mcp_flags
from mcp_server.context import user_tool


@user_tool(scope="generate", story="CORE-41", llm_limit=("api.v2.voices.analyse", mcp_flags.llm_rate_limit),
           title="Analyse writing samples",
           description="""
Turn a few things the user wrote into a voice prompt that drafts can be written in. Pass
2-5 posts, emails or articles, separated by blank lines: 300 to 20,000 characters in all.
Use only text the user wrote themselves. Saves nothing: show the result, and call
save_voice if they want to keep it. Uses AI credit (one call).
""")
async def analyse_writing_samples(samples: str) -> dict:
    from domains.voice.public import analyse
    result = await analyse(samples)  # 422 with the web app's message; no LLM call then
    return {"suggested_name": "My voice", "voice_prompt": result["suggested_prompt"]}


@user_tool(scope="write", story="CORE-41", title="Save a voice",
           description="""
Save a voice the user wants to keep: a name and the voice prompt (for example from
analyse_writing_samples). Returns its voice_id. Use set_project_voice to write a
campaign in it.
""")
def save_voice(name: str, prompt: str) -> dict:
    from domains.voice.public import create_voice
    voice = create_voice(name, prompt)
    return {"voice_id": voice["id"], "name": voice["name"]}


@user_tool(scope="write", story="CORE-41", idempotent=True, title="Update a voice",
           description="Change a saved voice's name, its prompt, or both. Leave out what stays the same.")
def update_voice(voice_id: str, name: Optional[str] = None, prompt: Optional[str] = None) -> dict:
    from domains.voice.public import update_voice as update
    voice = update(voice_id, name, prompt)
    return {"voice_id": voice_id, "name": voice["name"]}
