"""D3 drafting commands and queries (04a §2.3). REST (api/v2/drafting.py), MCP
(mcp_server/draft_tools.py) and the idea card all come through here, so they agree on
what a draft is and which one is current.

Reads ideas, surveys, channels, templates and voices through the modules that own them
today. Those calls become the other domains' public APIs as steps 4-9 move them.
"""
import logging
import os
from typing import Awaitable, Callable, Dict, List, Optional

from fastapi import HTTPException

from domains.drafting import repository
from domains.drafting.model import (MAX_HTML_CHARS, MAX_PROMPT_CHARS, ORIGINS, DraftVersion,
                                    parse_delta, restrict_html)

logger = logging.getLogger(__name__)
DEBUG = os.environ.get("DEBUG", "").lower() in ("true", "1", "yes")

MAX_IDEAS_PER_BATCH = 25
MAX_HISTORY_PAGE = 100

# Shown on an idea that failed to draft. The exception itself is logged, never returned:
# it can carry provider error text, URLs or keys (the CORE-10 rule).
GENERATION_FAILED = "The AI request failed or timed out. Try this one again."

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


def _problem(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


# ---- what drafting reads from the other domains ---------------------------------------

def _ideas(project_id: str) -> Dict[str, dict]:
    from project_brainstorming_ideas import get_raw_ideas
    return {idea["id"]: idea for idea in get_raw_ideas(project_id)}


def _require_project(project_id: str) -> None:
    from buttons_handler import get_projects
    if not any(p.get("id") == project_id for p in get_projects()):
        raise _problem(404, "project_not_found", "No project with that id.")


def require_idea(project_id: str, idea_id: str) -> dict:
    """BR-DRAFT-01: drafts exist only for ideas that exist."""
    _require_project(project_id)
    idea = _ideas(project_id).get(idea_id)
    if idea is None:
        raise _problem(404, "idea_not_found", "No post idea with that id in this project.")
    return idea


def _channel(platform: str) -> dict:
    from channels import find_channel
    return find_channel(platform) or {}


def _project_voice_id(project_id: str) -> Optional[str]:
    from voice_manager import get_project_voice
    return (get_project_voice(project_id) or {}).get("voice_id")


def _voice_prompt(voice_id: Optional[str]) -> Optional[str]:
    if not voice_id:
        return None
    from voice_manager import get_voice_prompt
    return get_voice_prompt(voice_id)


def _context(project_id: str) -> str:
    """The saved business and project answers, read here - never copies a client sent
    (DRAFT-FR-003, fixes L-04)."""
    from brainstorm_agent import load_brainstorm_inputs
    inputs = load_brainstorm_inputs(project_id)
    parts = []
    if inputs.business_survey:
        parts.append(f"Business Survey: {inputs.business_survey}")
    strategic = {k: (v.model_dump() if hasattr(v, "model_dump") else v)
                 for k, v in (inputs.strategic_survey or {}).items()}
    if strategic:
        parts.append(f"Strategic Survey: {strategic}")
    return "\n".join(parts)


def _keep_editor_items(project_id: str, ideas: List[dict]) -> None:
    """Until step 4 drops `items`, the Content Editor's idea dropdown lists a project's
    items rows, so a drafted idea needs one (what the original draft batch wrote)."""
    from datetime import datetime
    from buttons_handler import get_items, persist_items
    from models import DropDownItem
    existing = {i.get("id"): i for i in get_items(project_id) if i.get("id")}
    if all(idea["id"] in existing for idea in ideas):
        return
    now = datetime.now().isoformat()
    rows = [DropDownItem(id=i["id"], name=i.get("name") or "", parent=project_id,
                         create_datetime=i.get("create_datetime") or now, replace_datetime=now)
            for i in existing.values()]
    rows += [DropDownItem(id=idea["id"], name=idea.get("title") or "", parent=project_id,
                          create_datetime=now, replace_datetime=now)
             for idea in ideas if idea["id"] not in existing]
    persist_items(project_id, rows)


async def _write(prompt_text: str, llm_id: Optional[str], voice_id: Optional[str]):
    """One model call. Returns (restricted html, the llm id that served it)."""
    from llm_selection import resolve_pipeline_llm_id
    from prompt import prompt
    from quill_html_to_delta import extract_html
    from rag_run import content_agent_create
    agent = content_agent_create(llm_id or resolve_pipeline_llm_id(), _voice_prompt(voice_id))
    result = await agent.invoke(prompt(prompt_text))
    html = restrict_html(extract_html(result.output))
    return html, agent.llm_selected.get("id") or llm_id


def _delta_for(html: str) -> List[dict]:
    from quill_html_to_delta import html_to_delta
    return parse_delta(html_to_delta(html))


# ---- queries ------------------------------------------------------------------------

def current(project_id: str, idea_id: str) -> Optional[DraftVersion]:
    """The idea's current draft: its newest version, whatever channel (fixes L-06)."""
    return repository.current(project_id, idea_id)


def current_for_project(project_id: str) -> Dict[str, DraftVersion]:
    return repository.current_for_project(project_id)


def history(project_id: str, idea_id: str, limit: int = 20, cursor: Optional[str] = None):
    """(versions newest first, next_cursor)."""
    require_idea(project_id, idea_id)
    limit = max(1, min(int(limit), MAX_HISTORY_PAGE))
    before = None
    if cursor:
        try:
            created_at, rowid = cursor.rsplit("|", 1)
            before = (created_at, int(rowid))
        except ValueError:
            raise _problem(422, "bad_cursor", "That cursor isn't one this API gave out.")
    versions, next_key = repository.history(project_id, idea_id, limit, before)
    return versions, (f"{next_key[0]}|{next_key[1]}" if next_key else None)


def activity() -> Dict[tuple, str]:
    """{(project_id, idea_id): time of the newest version}, for the working list."""
    return repository.activity()


# ---- commands -----------------------------------------------------------------------

def _check_origin(origin: str) -> None:
    if origin not in ORIGINS:
        raise ValueError(f"unknown draft origin {origin!r}")


def save_manual(project_id: str, idea_id: str, *, html: str, delta=None,
                base_version_id: Optional[str] = None, check_base: bool = True,
                origin: str = "manual") -> DraftVersion:
    """Store text the user (or their assistant) wrote as the idea's newest version.

    check_base: the editor says which version its text started from, and the save is
    refused with 409 if another tab or the assistant has written one since (DRAFT-FR-007,
    fixes API-GAP-04). The assistant's save_draft has no base and always appends.
    """
    _check_origin(origin)
    idea = require_idea(project_id, idea_id)
    if not html or not html.strip():
        raise _problem(422, "empty_draft", "There's no text to save.")
    if len(html) > MAX_HTML_CHARS:
        raise _problem(422, "draft_too_long", f"Keep a draft under {MAX_HTML_CHARS:,} characters.")
    clean = restrict_html(html)
    ops = parse_delta(delta) if delta is not None else []
    channel = _channel(idea.get("platform", ""))
    version = DraftVersion(id="", project_id=project_id, idea_id=idea_id,
                           channel_id=channel.get("id") or idea.get("platform", ""),
                           origin=origin, html=clean, delta=ops or _delta_for(clean))
    if not check_base:
        return repository.insert(version)
    written, now_current = repository.insert_if_current(version, base_version_id)
    if not written:
        raise HTTPException(status_code=409, detail={
            "code": "stale_version",
            "message": "This draft changed since you opened it. Reload to see the newest version.",
            "current_version_id": now_current.id if now_current else None,
        })
    return version


async def revise(project_id: str, idea_id: str, *, prompt_text: str,
                 base_version_id: Optional[str] = None, check_base: bool = True,
                 template_id: Optional[str] = None, llm_id: Optional[str] = None,
                 origin: str = "revised") -> DraftVersion:
    """Re-prompt the idea's draft and store the reply as its newest version.

    prompt_text is the request as written: the Content Editor composes it from its
    template, the user's fields and the text on screen. Always in the project's voice
    (DRAFT-FR-008: the editor used to send none, API-GAP-13).
    """
    _check_origin(origin)
    idea = require_idea(project_id, idea_id)
    prompt_text = (prompt_text or "").strip()
    if not prompt_text:
        raise _problem(422, "empty_instruction", "Write what you'd like changed.")
    if len(prompt_text) > MAX_PROMPT_CHARS:
        raise _problem(422, "instruction_too_long",
                       f"Keep the request under {MAX_PROMPT_CHARS:,} characters.")
    if check_base:
        now_current = repository.current(project_id, idea_id)
        if (now_current.id if now_current else None) != base_version_id:
            raise HTTPException(status_code=409, detail={
                "code": "stale_version",
                "message": "This draft changed since you opened it. Reload to see the newest version.",
                "current_version_id": now_current.id if now_current else None,
            })
    voice_id = _project_voice_id(project_id)
    html, used_llm = await _write(prompt_text, llm_id, voice_id)
    channel = _channel(idea.get("platform", ""))
    return repository.insert(DraftVersion(
        id="", project_id=project_id, idea_id=idea_id,
        channel_id=channel.get("id") or idea.get("platform", ""), origin=origin,
        html=html, delta=_delta_for(html), template_id=template_id, llm_id=used_llm,
        voice_id=voice_id, instruction=prompt_text))


def compose_revision(project_id: str, idea_id: str, instruction: str,
                     template_id: Optional[str] = None) -> tuple:
    """The assistant's revise (MCP revise_draft): the instruction placed into the idea's
    editor template (or the one named, or BUILT_IN_REVISE) with {Content} the current
    draft. Returns (prompt_text, template or None)."""
    import json
    from prompt import fill_draft_template, get_prompt_templates
    idea = require_idea(project_id, idea_id)
    latest = repository.current(project_id, idea_id)
    if latest is None:
        raise _problem(400, "no_draft", "Draft this idea first.")
    channel = _channel(idea.get("platform", ""))
    channel_id = channel.get("id") or idea.get("platform", "")
    templates = json.loads(get_prompt_templates(channel_id) or "[]")
    template = None
    if template_id:
        template = next((t for t in templates if t["id"] == template_id), None)
        if template is None:
            raise _problem(404, "template_not_found",
                           "No editor template with that id for this idea's channel.")
    elif templates:
        template = templates[0]
    max_length = channel.get("max_length")
    text = fill_draft_template(template["template"] if template else BUILT_IN_REVISE, {
        "Content": latest.html,
        "Additional_Context": instruction,
        "Prefered_Length": f"under {max_length} characters" if max_length else "",
        "Channel": channel.get("name") or idea.get("platform", ""),
        "ChannelGuidance": channel.get("guidance") or "",
    })
    return text, template


async def draft_batch(project_id: str, idea_ids: List[str], voice_id: Optional[str] = None,
                      origin: str = "generated",
                      on_progress: Optional[Callable[[int, int, str], Awaitable[None]]] = None
                      ) -> List[dict]:
    """Draft each idea from its channel's drafting template, in `voice_id` (else the
    project's voice). One model call per idea, at most 25 (DRAFT-FR-001). An idea that
    fails is reported and the rest carry on. Returns one result per idea, in order."""
    from plugins.llm_provider import ProviderUnavailable
    from prompt import fill_draft_template, resolve_draft_template

    _check_origin(origin)
    idea_ids = list(dict.fromkeys(idea_ids or []))
    if not idea_ids:
        raise _problem(422, "no_ideas", "Choose at least one idea to draft.")
    if len(idea_ids) > MAX_IDEAS_PER_BATCH:
        raise _problem(422, "batch_too_large",
                       f"Draft up to {MAX_IDEAS_PER_BATCH} ideas at a time.")
    _require_project(project_id)
    ideas = _ideas(project_id)
    unknown = [i for i in idea_ids if i not in ideas]
    if unknown:
        raise _problem(404, "idea_not_found", f"No idea with that id: {', '.join(unknown)}.")
    if voice_id is not None:
        from voice_manager import get_voices
        if not any(v["id"] == voice_id for v in get_voices()):
            raise _problem(404, "voice_not_found", "No voice with that id.")
    voice_id = voice_id or _project_voice_id(project_id)
    context = _context(project_id)

    results = []
    for done, idea_id in enumerate(idea_ids, start=1):
        idea = ideas[idea_id]
        platform = idea.get("platform", "")
        result = {"idea_id": idea_id, "title": idea.get("title", ""), "platform": platform,
                  "status": "failed", "version": None, "template": None, "reason": None}
        template, is_fallback = resolve_draft_template(platform)
        if not template:
            result["reason"] = (f"No drafting template for {platform}. Add one in Config "
                                f"Manager → Prompts with the tag platform:{platform}.")
        else:
            result["template"] = f"{template['name']} (generic)" if is_fallback else template["name"]
            channel = _channel(platform)
            max_length = channel.get("max_length")
            filled = fill_draft_template(template["template"], {
                "Title": idea.get("title", ""),
                "Description": idea.get("description", ""),
                "Goal": idea.get("goal", ""),
                "Platform": platform,
                "ContentType": idea.get("content_type", ""),
                "ChannelGuidance": channel.get("guidance") or "",
                "MaxLength": str(max_length) if max_length else "",
            })
            try:
                html, used_llm = await _write(f"{context}\n\n{filled}", None, voice_id)
                version = repository.insert(DraftVersion(
                    id="", project_id=project_id, idea_id=idea_id,
                    channel_id=channel.get("id") or platform, origin=origin, html=html,
                    delta=_delta_for(html), template_id=template["id"], llm_id=used_llm,
                    voice_id=voice_id))
                result.update(status="drafted", version=version)
            except ProviderUnavailable as e:
                # An LLM-provider plugin said why (CORE-53): text it chose, safe to show.
                logger.warning("Provider could not draft idea %s", idea_id)
                result["reason"] = e.detail
            except HTTPException:
                raise
            except Exception as e:
                logger.error("Drafting idea %s failed: %s", idea_id, e, exc_info=DEBUG)
                result["reason"] = GENERATION_FAILED
        results.append(result)
        if on_progress is not None:
            try:
                await on_progress(done, len(idea_ids), idea.get("title", ""))
            except Exception as e:   # progress is a courtesy; never fail the batch for it
                logger.warning("Progress report failed: %s", e)

    drafted = [ideas[r["idea_id"]] for r in results if r["status"] == "drafted"]
    if drafted:
        try:
            _keep_editor_items(project_id, drafted)
        except Exception as e:
            logger.warning("Could not add drafted ideas to the editor's list: %s", e)
    return results
