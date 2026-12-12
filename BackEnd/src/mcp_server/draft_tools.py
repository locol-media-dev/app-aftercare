"""Draft tools: generate, revise and save posts (CORE-40; skills 7 and 8 in CORE-33).

Every version written here is a D3 draft version (domains/drafting, step 3), so it shows
in the Content Editor's History pane and as the idea's draft in the web app. Its origin
is recorded as assistant_generated / assistant_revised / assistant_saved, so
get_draft_history labels it without guessing.

- generate_drafts runs the same draft batch as the web app (drafting.draft_batch) with
  a few ideas per call (AFTERCARE_MCP_MAX_DRAFTS_PER_CALL, default 3), and an MCP
  progress notification after each one. Ideas are drafted one after another and each can
  take up to AFTERCARE_LLM_REQUEST_TIMEOUT, which is why the cap is small: a call has to
  finish inside the ingress read timeout and the client's own.
- revise_draft re-prompts the current version the way the Content Editor does: an
  editor template for the idea's channel (or the one named), with {Content} the
  current draft as HTML and {Additional_Context} the user's instruction.
- save_draft stores the user's own text without an AI call. Markdown (or HTML, reduced
  to the same safe tag set) becomes HTML and the editor's Delta.

No tool posts anything. Each result says so.
"""

from typing import List, Literal, Optional

from fastapi import HTTPException
from mcp.server.fastmcp import Context

import mcp_flags
from mcp_server import lookups
from mcp_server.context import user_tool

NOT_POSTED = "Nothing has been posted. Copy the draft to {channel} when you're happy with it."
MAX_INSTRUCTION = 2000
MAX_SAVED_TEXT = 50_000

def _not_posted(platform: str) -> str:
    return NOT_POSTED.format(channel=platform or "your channel")


@user_tool(scope="generate", story="CORE-40", title="Draft posts",
           llm_limit=("api.v2.drafting.generate_drafts", mcp_flags.llm_batch_rate_limit),
           description="""
Draft the chosen post ideas (by idea_id), each from its channel's drafting template, in
the project's voice unless you name another. Up to 3 ideas per call; call again for the
rest. Uses AI credit: one call per idea. Every draft is saved as the idea's latest
version. Nothing is posted.
""")
async def generate_drafts(project_id: str, idea_ids: List[str], voice_id: Optional[str] = None,
                          ctx: Context = None) -> dict:
    from domains.drafting import public as drafting
    from html_markdown import html_to_markdown

    cap = mcp_flags.max_drafts_per_call()
    if not idea_ids:
        raise HTTPException(status_code=400, detail="Name at least one idea_id to draft.")
    if len(idea_ids) > cap:
        raise HTTPException(status_code=400, detail=f"Draft up to {cap} posts per request. Call again for the rest.")
    lookups.require_project(project_id)

    async def progress(done, total, title):
        if ctx is not None:
            await ctx.report_progress(done, total, f"Drafted {done} of {total}: {title}")

    batch = await drafting.draft_batch(project_id, idea_ids, voice_id,
                                       origin="assistant_generated", on_progress=progress)
    results = []
    for r in batch:
        version = r["version"]
        results.append({
            "idea_id": r["idea_id"],
            "title": r["title"],
            "platform": r["platform"],
            "status": r["status"],
            "draft": html_to_markdown(version.html) if version else None,
            "template": r["template"],
            **({"reason": r["reason"]} if not version else {}),
        })
    return {"results": results, "llm_calls_made": sum(1 for r in results if r["template"]),
            "message": "Nothing has been posted. Copy each draft to its channel when you're happy with it."}


@user_tool(scope="generate", story="CORE-40", title="Revise a draft",
           llm_limit=("api.v2.drafting.revise_draft", mcp_flags.llm_rate_limit),
           description="""
Rework an idea's latest draft with the user's instruction ("shorter", "less salesy",
"add the oven story"), the way the Content Editor's re-prompt does, in the project's
voice. Saves the result as the newest version and returns it as Markdown. Uses AI credit
(one call). Nothing is posted.
""")
async def revise_draft(project_id: str, idea_id: str, instruction: str,
                       prompt_template_id: Optional[str] = None) -> dict:
    from domains.drafting import public as drafting
    from html_markdown import html_to_markdown

    instruction = (instruction or "").strip()
    if not instruction or len(instruction) > MAX_INSTRUCTION:
        raise HTTPException(status_code=400,
                            detail=f"Give an instruction of 1 to {MAX_INSTRUCTION:,} characters.")
    idea = lookups.require_idea(project_id, idea_id)
    prompt_text, template = drafting.compose_revision(project_id, idea_id, instruction,
                                                      prompt_template_id)
    version = await drafting.revise(project_id, idea_id, prompt_text=prompt_text,
                                    check_base=False, origin="assistant_revised",
                                    template_id=template["id"] if template else None)
    return {"idea_id": idea_id, "title": idea["title"], "draft": html_to_markdown(version.html),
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
    from domains.drafting import public as drafting
    from html_markdown import html_to_markdown, markdown_to_html

    idea = lookups.require_idea(project_id, idea_id)
    if not text or not text.strip():
        raise HTTPException(status_code=400, detail="There's no text to save.")
    if len(text) > MAX_SAVED_TEXT:
        raise HTTPException(status_code=400, detail=f"That's too long to save: keep it under {MAX_SAVED_TEXT:,} characters.")
    # HTML from an assistant is reduced to the Markdown tag set first, so whatever it
    # contained beyond that (scripts, styles, attributes) never reaches storage.
    markdown = text if format == "markdown" else html_to_markdown(text)
    version = drafting.save_manual(project_id, idea_id, html=markdown_to_html(markdown),
                                   check_base=False, origin="assistant_saved")
    return {"idea_id": idea_id, "title": idea["title"], "saved": True,
            "draft": html_to_markdown(version.html), "message": _not_posted(idea["platform"])}
