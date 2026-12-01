"""Draft tools: generate, revise and save posts (CORE-40; skills 7 and 8 in CORE-33).

Every version written here is an ordinary query_history row, so it shows in the
Content Editor's History pane and as the idea's draft in the web app, and its
`fields` column says where it came from (mcp:generated / mcp:revised / mcp:saved), so
get_draft_history labels it without guessing.

- generate_drafts reuses process_generate_project_items - the REST drafting path -
  with the surveys loaded server-side, a few ideas per call (AFTERCARE_MCP_MAX_DRAFTS_PER_CALL,
  default 3), and an MCP progress notification after each one. Ideas are drafted one
  after another and each can take up to AFTERCARE_LLM_REQUEST_TIMEOUT, which is why the cap
  is small: a call has to finish inside the ingress read timeout and the client's own.
- revise_draft re-prompts the latest version the way the Content Editor does: an
  editor template for the idea's channel (or the one named), with {Content} the
  current draft as HTML and {Additional_Context} the user's instruction.
- save_draft stores the user's own text without an AI call. Markdown (or HTML, reduced
  to the same safe tag set) becomes HTML and the editor's Delta.

No tool posts anything. Each result says so.
"""

import json
from typing import List, Literal, Optional

from fastapi import HTTPException
from mcp.server.fastmcp import Context

import mcp_flags
from mcp_server import lookups
from mcp_server.context import user_tool

NOT_POSTED = "Nothing has been posted. Copy the draft to {channel} when you're happy with it."
MAX_INSTRUCTION = 2000
MAX_SAVED_TEXT = 50_000

# Used when the idea's channel has no editor template of its own. Channel-neutral: the
# channel's name and guidance come from the user's own channel row.
BUILT_IN_REVISE = """\
Revise this {Channel} post as the instruction says. Keep the author's facts and voice;
change only what the instruction asks for.

Instruction: {Additional_Context}

{ChannelGuidance}

Current draft (HTML):
{Content}

Return only the revised post, as HTML using p, b, i, ul, ol, li, h1 and h2.
"""


def _not_posted(platform: str) -> str:
    return NOT_POSTED.format(channel=platform or "your channel")


def _project_voice(project_id: str) -> Optional[str]:
    from voice_manager import get_project_voice
    return (get_project_voice(project_id) or {}).get("voice_id")


def _check_voice(voice_id: Optional[str]) -> None:
    if voice_id is None:
        return
    from voice_manager import get_voices
    if not any(v["id"] == voice_id for v in get_voices()):
        raise HTTPException(status_code=404, detail=lookups.NO_VOICE)


@user_tool(scope="generate", story="CORE-40", title="Draft posts",
           llm_limit=("main.generate_project_items_endpoint", mcp_flags.llm_batch_rate_limit),
           description="""
Draft the chosen post ideas (by idea_id), each from its channel's drafting template, in
the project's voice unless you name another. Up to 3 ideas per call; call again for the
rest. Uses AI credit: one call per idea. Every draft is saved as the idea's latest
version. Nothing is posted.
""")
async def generate_drafts(project_id: str, idea_ids: List[str], voice_id: Optional[str] = None,
                          ctx: Context = None) -> dict:
    from brainstorm_agent import load_brainstorm_inputs
    from generate_items_models import GenerateItemsRequest, SelectedIdea
    from generate_project_items import process_generate_project_items
    from persist_data import get_project_data
    from project_brainstorming_ideas import get_raw_ideas
    from html_markdown import html_to_markdown

    cap = mcp_flags.max_drafts_per_call()
    if not idea_ids:
        raise HTTPException(status_code=400, detail="Name at least one idea_id to draft.")
    if len(idea_ids) > cap:
        raise HTTPException(status_code=400, detail=f"Draft up to {cap} posts per request. Call again for the rest.")
    lookups.require_project(project_id)
    by_id = {idea["id"]: idea for idea in get_raw_ideas(project_id)}
    unknown = [i for i in idea_ids if i not in by_id]
    if unknown:
        raise HTTPException(status_code=404, detail=f"No idea with that id: {', '.join(unknown)}.")
    _check_voice(voice_id)

    business = load_brainstorm_inputs(project_id).business_survey
    strategic = (get_project_data(project_id) or {}).get("survey_data") or {}
    selected = [SelectedIdea(id=i, title=by_id[i].get("title", ""), description=by_id[i].get("description", ""),
                             content_type=by_id[i].get("content_type", ""), platform=by_id[i].get("platform", ""),
                             goal=by_id[i].get("goal", "")) for i in dict.fromkeys(idea_ids)]
    request = GenerateItemsRequest(project_id=project_id, business_survey=business,
                                   strategic_survey=strategic, selected_ideas=selected,
                                   voice_id=voice_id or _project_voice(project_id))

    async def progress(done, total, title):
        if ctx is not None:
            await ctx.report_progress(done, total, f"Drafted {done} of {total}: {title}")

    response = await process_generate_project_items(request, on_progress=progress,
                                                    history_fields="mcp:generated")
    if not response.success:
        raise HTTPException(status_code=422, detail=response.error or "Drafting failed. Try again.")
    items = (response.data or {}).get("items_dict", {})
    results = []
    for idea in selected:
        item = items.get(idea.id, {})
        html = item.get("generated_content")
        results.append({
            "idea_id": idea.id,
            "title": idea.title,
            "platform": idea.platform,
            "status": "drafted" if html else "failed",
            "draft": html_to_markdown(html) if html else None,
            "template": item.get("prompt_template_used"),
            **({"reason": item.get("generation_error")} if not html else {}),
        })
    return {"results": results, "llm_calls_made": sum(1 for r in results if r["template"]),
            "message": "Nothing has been posted. Copy each draft to its channel when you're happy with it."}


def _editor_template(channel_id: str, prompt_template_id: Optional[str]) -> Optional[dict]:
    """The editor template to revise with: the one named, else the channel's first."""
    from prompt import get_prompt_templates
    templates = json.loads(get_prompt_templates(channel_id) or "[]")
    if prompt_template_id:
        for template in templates:
            if template["id"] == prompt_template_id:
                return template
        raise HTTPException(status_code=404, detail="No editor template with that id for this idea's channel.")
    return templates[0] if templates else None


@user_tool(scope="generate", story="CORE-40", title="Revise a draft",
           llm_limit=("main._llm_invoke", mcp_flags.llm_rate_limit),
           description="""
Rework an idea's latest draft with the user's instruction ("shorter", "less salesy",
"add the oven story"), the way the Content Editor's re-prompt does, in the project's
voice. Saves the result as the newest version and returns it as Markdown. Uses AI credit
(one call). Nothing is posted.
""")
async def revise_draft(project_id: str, idea_id: str, instruction: str,
                       prompt_template_id: Optional[str] = None) -> dict:
    from channels import find_channel
    from html_markdown import html_to_markdown
    from models import LLMQuery
    from prompt import fill_draft_template
    from rag_run import invoke

    instruction = (instruction or "").strip()
    if not instruction or len(instruction) > MAX_INSTRUCTION:
        raise HTTPException(status_code=400,
                            detail=f"Give an instruction of 1 to {MAX_INSTRUCTION:,} characters.")
    idea = lookups.require_idea(project_id, idea_id)
    latest = lookups.latest_draft_row(project_id, idea_id)
    if latest is None:
        raise HTTPException(status_code=400, detail="Draft this idea first.")

    channel = find_channel(idea["platform"]) or {}
    channel_id = channel.get("id") or idea["platform"]
    template = _editor_template(channel_id, prompt_template_id)
    template_text = template["template"] if template else BUILT_IN_REVISE
    max_length = channel.get("max_length")
    query = fill_draft_template(template_text, {
        "Content": latest["raw_output"],
        "Additional_Context": instruction,
        "Prefered_Length": f"under {max_length} characters" if max_length else "",
        "Channel": channel.get("name") or idea["platform"],
        "ChannelGuidance": channel.get("guidance") or "",
    })
    result = await invoke(LLMQuery(
        project_id=project_id, item_id=idea_id, channel_id=channel_id,
        prompt_id=template["id"] if template else None,
        content=latest["response"] or latest["content"] or "",
        fields="mcp:revised", llm="", prompt_template=template_text, query=query,
        panel_fractions="", rag_on_off=False, voice_id=_project_voice(project_id),
    ))
    return {"idea_id": idea_id, "title": idea["title"], "draft": html_to_markdown(result.output),
            "template": template["name"] if template else "built-in revise",
            "message": _not_posted(idea["platform"])}


@user_tool(scope="write", story="CORE-40", title="Save a draft",
           description="""
Save text as an idea's newest draft version, without any AI call: the user's own edits,
or a version you agreed with them. Markdown by default (or html). Opening the idea in
the Content Editor afterwards shows exactly this version. Nothing is posted.
""")
def save_draft(project_id: str, idea_id: str, text: str,
               format: Literal["markdown", "html"] = "markdown") -> dict:
    from channels import find_channel
    from html_markdown import html_to_markdown, markdown_to_html
    from persist_history import insert_query_history
    from quill_html_to_delta import html_to_delta

    idea = lookups.require_idea(project_id, idea_id)
    if not text or not text.strip():
        raise HTTPException(status_code=400, detail="There's no text to save.")
    if len(text) > MAX_SAVED_TEXT:
        raise HTTPException(status_code=400, detail=f"That's too long to save: keep it under {MAX_SAVED_TEXT:,} characters.")
    # HTML from an assistant is reduced to the Markdown tag set first, so whatever it
    # contained beyond that (scripts, styles, attributes) never reaches storage.
    markdown = text if format == "markdown" else html_to_markdown(text)
    html = markdown_to_html(markdown)
    delta = json.dumps(html_to_delta(html))
    channel = find_channel(idea["platform"]) or {}
    # Written directly rather than through rag_run.save_content, which stores plain
    # text as raw_output; HTML keeps the formatting for get_draft and the idea card.
    insert_query_history(project_id, idea_id, channel.get("id") or idea["platform"], None,
                         delta, "mcp:saved", "", "", lookups.MANUAL_SAVE_QUERY, delta, "", False, html)
    return {"idea_id": idea_id, "title": idea["title"], "saved": True,
            "draft": html_to_markdown(html), "message": _not_posted(idea["platform"])}
