from fastapi import FastAPI, Query, Header, HTTPException, Depends, Request
from pydantic import BaseModel, Field
import os
import uvicorn
import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.concurrency import run_in_threadpool
from typing import Any, Literal, Optional

from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
import api_errors
from slowapi.middleware import SlowAPIMiddleware

from jwt_auth import get_current_user_from_token, get_user_from_header

from models import LLMQuery,DropDowndropdownList,HistoryQuery,SaveProjectRequest,LLMConfig,LLMConfigUpdate,ChannelConfig,ChannelConfigUpdate,PromptConfig,PromptConfigUpdate
from config_manager import (
    get_all_llms, create_llm, update_llm, delete_llm,
    get_all_channels, create_channel, update_channel, delete_channel,
    get_all_prompts, create_prompt, update_prompt, delete_prompt
)
from brainstorm_models import BrainstormRequest, SaveBrainstormIdeasRequest, SaveBrainstormIdeasResponse
from generate_items_models import GenerateItemsRequest, GenerateItemsResponse
from generate_project_items import process_generate_project_items 
from business_models import SaveBusinessSurveyRequest, GetBusinessSurveyResponse
from user_models import (
    RegisterUserRequest, RegisterUserResponse, LoginUserRequest, LoginUserResponse,
    HoldInfo, RedeemHoldRequest, RedeemHoldResponse,
    ResendHoldLinkRequest, ResendHoldLinkResponse,
)
from rag_run import invoke, save_content, content_agent_create
from brainstorm_agent import brainstorm_agent_create, brainstorm_agent_invoke
from story_creation_models import StoryCreationRequest
from story_creation_agent import story_creation_agent_create, story_creation_agent_invoke
from story_ideas import get_story_ideas
from find_your_voice import find_your_voice_invoke, FindYourVoiceRequest
from brainstorm_content_snippet import idea_brainstorm_invoke, IdeaBrainstormRequest, get_brainstorm_content_snippets
from voice_manager import (
    SaveVoiceRequest, UpdateVoiceRequest, SetProjectVoiceRequest,
    save_voice, get_voices, update_voice, delete_voice,
    get_project_voice, set_project_voice,
)
from persist_data import save_project_data, get_project_data, check_item_for_llm_channel
from project_brainstorming_ideas import get_project_brainstorming_ideas_endpoint, save_project_brainstorming_ideas_endpoint
from business_survey import save_business_survey_data, get_business_survey_data
from user_management import register_user as register_user_db, login_user as login_user_db
from db_manager import set_current_user, get_current_user, get_db_connection, ensure_user_defaults_seeded
import shared_db
import holds
import plugins
from plugins import delivery as plugin_delivery
from plugins import outbox as plugin_outbox
from plugins import registry as plugin_registry
from plugins.redemption import redeem as redeem_hold_link
from plugins import resend as hold_resend
from plugins import ui_actions as plugin_ui_actions
from plugins import ui_submissions as plugin_ui_submissions
from plugins.service_api import build_router as build_plugin_router
from mcp_server import runtime as mcp_runtime
from prompt import get_prompt_templates
from persist_history import retrieve_query_history
from buttons_handler import get_projects,persist_projects,get_items,persist_items,get_channels,get_llms


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup work. Until now main.py had none; everything was lazy.

    The shared schema is still created lazily by the modules that own each table, so
    a failure here is logged rather than raised: the app starts exactly as it did
    before this hook existed, and the first register/login retries the CREATE.
    """
    try:
        await run_in_threadpool(shared_db.init_shared_schema)
    except Exception as e:
        print(f"[ERROR] Shared database schema could not be initialised at startup: {e}")
    outbox_task = None
    if plugins.enabled():
        # Loaded now so config problems are in the log at startup, not at the first
        # sign-up. load() never raises: a bad config blocks registration only.
        await run_in_threadpool(plugin_registry.load)
        # Async plugin events (plugins/outbox.py). One task in this one process: the
        # deployment is a single replica (CLAUDE.md §4.8).
        outbox_task = asyncio.create_task(plugin_outbox.run_forever())
    # The MCP interface (CORE-35): built here, once per start, only if it is on. It
    # shares the slowapi limiter so tools and REST routes spend one budget.
    async with mcp_runtime.lifespan(limiter):
        yield
    if outbox_task is not None:
        outbox_task.cancel()
        with suppress(asyncio.CancelledError):
            await outbox_task
    plugin_delivery.close()


# FastAPI's interactive docs (/docs, /redoc) are off unless AFTERCARE_API_DOCS_ENABLED
# (API-GAP-20): a "try it out" console on a published port is for debugging, not for
# an install others can reach. The OpenAPI document itself (/openapi.json) stays
# published (GEN-API-009): it's the API's contract for clients and the benchmark, it
# describes routes that are in this open-source code anyway, and every route in it
# still needs a token.
def api_docs_urls() -> dict:
    """FastAPI's docs_url, redoc_url and openapi_url for the current environment."""
    on = os.environ.get("AFTERCARE_API_DOCS_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")
    return {"docs_url": "/docs" if on else None,
            "redoc_url": "/redoc" if on else None,
            "openapi_url": "/openapi.json"}


app = FastAPI(lifespan=lifespan, **api_docs_urls())

# No cross-origin browser access by default. Nothing needs it: the Content Editor
# is served from /www by this same app, and Web talks to the API server-side with
# requests, where CORS never applies. Set AFTERCARE_CORS_ALLOW_ORIGINS (comma-separated)
# only if you serve the editor from a different origin than the API - i.e. if
# AFTERCARE_WWW_URL and AFTERCARE_API_URL point at different hosts.
_cors_origins = [
    origin.strip()
    for origin in os.environ.get("AFTERCARE_CORS_ALLOW_ORIGINS", "").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

def _rate_limit_key(request: Request) -> str:
    """Key by the real client IP. BackEnd's public port is only ever reached
    through the k8s ingress, so X-Forwarded-For (set by that trusted hop) is
    safe to trust here; falls back to the socket peer for local/loopback calls."""
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else "unknown"

def _user_rate_limit_key(request: Request) -> str:
    """Key the credit-spending endpoints by authenticated user, not by IP.

    A valid token is what spends provider credit, and colleagues behind one NAT
    shouldn't eat each other's budget. Unauthenticated requests fall back to the
    IP key - they are about to 401 in the route's own dependency anyway."""
    user_id = get_user_from_header(request.headers.get("Authorization"))
    return f"user:{user_id}" if user_id else _rate_limit_key(request)

# Per-user ceilings for the endpoints that reach a provider. Far above interactive
# use - a person clicking Submit Prompt manages a handful a minute - and far below
# what a scripted token could burn. The batch limit is separate because
# /api/generate-project-items fans out to one LLM call per selected idea.
LLM_RATE_LIMIT = os.environ.get("AFTERCARE_LLM_RATE_LIMIT", "20/minute")
LLM_BATCH_RATE_LIMIT = os.environ.get("AFTERCARE_LLM_BATCH_RATE_LIMIT", "5/minute")

limiter = Limiter(key_func=_rate_limit_key)
app.state.limiter = limiter
# Every error is problem+json (api_errors.py, GEN-API-003); the 429 keeps slowapi's headers.
api_errors.install(app)
app.add_exception_handler(
    RateLimitExceeded,
    lambda request, exc: api_errors.rate_limited(request, exc, _rate_limit_exceeded_handler),
)
app.add_middleware(SlowAPIMiddleware)
# /api/mcp goes to the MCP server (mcp_server/runtime.py), which authenticates with
# assistant tokens and applies its own limits per tool. Added last, so it is outermost:
# MCP traffic never reaches the REST routes, and REST traffic passes straight through.
# A 404 while AFTERCARE_MCP_ENABLED is off.
app.add_middleware(mcp_runtime.MCPDispatch)

# The user guide as one static page, generated from docs/how-to-use.md by
# scripts/generate_help_page.py. Public like the editor's index.html: it is the guide
# and nothing per-user. It lives in help/ rather than www/help/ because the Stencil
# build empties www/ on every run, and it is mounted first so this prefix wins over
# /www below. html=True serves index.html for /www/help/.
app.mount("/www/help", StaticFiles(directory="help", html=True), name="help")
app.mount("/www", StaticFiles(directory="www"), name="www")

# www/build/ holds the compiled Stencil components that implement <quill-editor> and
# <quill-view>. Without them index.html still loads and the dropdowns still work, but the
# custom elements never register, so writing .content on them is a no-op and the Content
# Editor and History panes render nothing - with no console error and no failed API call.
# That is indistinguishable from a data bug from the browser, so say so loudly at startup.
if not os.path.isdir(os.path.join("www", "build")):
    print(
        "[WARN] www/build/ is missing - the Content Editor will load but render nothing. "
        "Its Quill web components are not built. Run 'npm install && npm run build' in FrontEnd/ "
        "and make sure www/build/ is committed so container images include it."
    )

async def ensure_user_context(user_id: str = Depends(get_current_user_from_token)):
    """Ensure user context is set for database operations using JWT authentication"""
    # A hold placed after this token was minted (holds.py) takes effect on the next
    # request, not when the 24h token expires. Checked before any seeding or Bifrost
    # work so a held account costs one SELECT and nothing else. Skipped when plugins
    # are off: nothing else can place a hold, so the query would always be empty.
    if plugins.enabled() and await run_in_threadpool(holds.has_holds, user_id):
        raise HTTPException(status_code=403, detail="account_on_hold")
    set_current_user(user_id)
    # Verify the context was set properly
    current = get_current_user()
    if current != user_id:
        raise HTTPException(status_code=500, detail="Failed to set user context")
    # Repair any channels/llms/prompts left missing or empty by a failed registration seed
    await run_in_threadpool(ensure_user_defaults_seeded, user_id)
    return user_id

# GET /api/load-buttons/{button} was removed in the v2 refactor's step 1 (04a §8,
# L-09, API-GAP-18): a GET that replaced the user's LLM rows (keys included) and
# channels from the seed YAML, with no caller left. POST /api/v2/defaults:restore,
# which only adds missing rows, replaces it in step 6.


@app.post("/api/llm-invoke/")
@limiter.limit(LLM_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _llm_invoke(request: Request, body: LLMQuery, user_id: str = Depends(ensure_user_context)):
    response = await invoke(body)
    return response

@app.post("/api/persist-content/")
async def _persist_content(body: LLMQuery, user_id: str = Depends(ensure_user_context)):
    response = await save_content(body)
    return response

@app.post("/api/get-history/")
async def _retrieve_query_history(body: HistoryQuery, user_id: str = Depends(ensure_user_context)):
    return retrieve_query_history(body)

@app.get("/api/get-prompt-templates/{selected}")
async def _get_prompt_templates(selected: str, user_id: str = Depends(ensure_user_context)):
    return get_prompt_templates(selected)

@app.post("/api/persist-projects/")
async def _persist_projects(body: DropDowndropdownList, user_id: str = Depends(ensure_user_context)):
    """Replace the whole project list (renames, reordering). Last writer wins: a list
    loaded before another client added a project deletes it. Create projects with
    POST /api/projects instead (CORE-38)."""
    return persist_projects(body.dropdownList)

@app.get("/api/get-projects/")
async def _get_projects(user_id: str = Depends(ensure_user_context)):
    return get_projects()

@app.post("/api/persist-items/")
async def _persist_items(
    body: DropDowndropdownList,
    parent: str = Query(default=""),
    user_id: str = Depends(ensure_user_context)
    ):
    return persist_items(parent,body.dropdownList)

@app.get("/api/get-items/{parent}")
async def _get_items(parent: str, user_id: str = Depends(ensure_user_context)):
    return get_items(parent)

@app.get("/api/get-channels/")
async def _get_channels(user_id: str = Depends(ensure_user_context)):
    return get_channels()

@app.get("/api/get-llms/")
async def _get_llms(user_id: str = Depends(ensure_user_context)):
    # The Content Editor's LLM dropdown. Provider-plugin LLMs the user can use right
    # now are listed after their own rows (CORE-53), so a re-prompt can pick one, and
    # the dropdown can start on one when it is the LLM in use.
    from starlette.concurrency import run_in_threadpool
    from plugins.llm_provider import provided_llms
    rows = get_llms()
    for provider in await run_in_threadpool(provided_llms, user_id):
        if provider.get("usable"):
            rows += [{"id": m["id"], "name": m["label"], "model": m["model"]} for m in provider["models"]]
    return rows


class LLMSelectionUpdate(BaseModel):
    llm_id: str = Field(..., min_length=1, max_length=200)


@app.get("/api/llm-selection")
async def _get_llm_selection(user_id: str = Depends(ensure_user_context)):
    """Which LLM the pipeline uses for this user (CORE-23, CORE-53). Never returns a key."""
    from starlette.concurrency import run_in_threadpool
    from llm_selection import get_selection
    # May ask a provider plugin for its status (a blocking call of up to 3 s), so it
    # runs off the event loop. The user ContextVar is copied into the worker.
    return await run_in_threadpool(get_selection)


@app.put("/api/llm-selection")
async def _set_llm_selection(body: LLMSelectionUpdate, user_id: str = Depends(ensure_user_context)):
    """Choose the LLM the pipeline uses: one of the user's own rows, or an LLM a provider
    plugin offers them (CORE-53)."""
    from starlette.concurrency import run_in_threadpool
    from llm_selection import set_selection
    return await run_in_threadpool(set_selection, body.llm_id)


@app.get("/api/llm-providers")
async def _get_llm_providers(user_id: str = Depends(ensure_user_context)):
    """LLMs offered to this user by provider plugins, with each provider's status (CORE-53).

    Empty when plugins are off or no plugin declares llm_provider. Nothing here names
    a specific plugin: it's whatever the operator declared in plugins.yaml.
    """
    from starlette.concurrency import run_in_threadpool
    from plugins.llm_provider import provided_llms
    return {"providers": await run_in_threadpool(provided_llms, user_id)}


class StarUpdate(BaseModel):
    starred: bool


@app.put("/api/projects/{project_id}/ideas/{idea_id}/star")
async def _set_idea_star(project_id: str, idea_id: str, body: StarUpdate,
                         user_id: str = Depends(ensure_user_context)):
    """Star or unstar a post idea - the user's "working on" marker (CORE-44). Idempotent."""
    from item_stars import set_star
    return await run_in_threadpool(set_star, project_id, idea_id, body.starred)


@app.get("/api/working-items")
async def _get_working_items(recent_limit: Optional[int] = Query(None, ge=1, le=100),
                             user_id: str = Depends(ensure_user_context)):
    """Starred ideas and the most recently worked-on ones, across projects (CORE-44).

    recent_limit is clamped to 1-20; unset uses AFTERCARE_RECENT_ITEMS_LIMIT (default 5).
    """
    from item_stars import working_items
    return await run_in_threadpool(working_items, recent_limit)


class StartPageUpdate(BaseModel):
    # Mirrors user_preferences.ALLOWED_START_PAGES; anything else is a 422.
    start_page: Literal["home", "hot_list"]


@app.get("/api/start-page")
async def _get_start_page(user_id: str = Depends(ensure_user_context)):
    """The screen this user lands on after logging in (CORE-47): home or hot_list."""
    from user_preferences import get_start_page
    return await run_in_threadpool(get_start_page)


@app.put("/api/start-page")
async def _set_start_page(body: StartPageUpdate, user_id: str = Depends(ensure_user_context)):
    """Choose the screen to land on after logging in (CORE-47)."""
    from user_preferences import set_start_page
    return await run_in_threadpool(set_start_page, body.start_page)


# ---- Assistant access tokens (CORE-34) ---------------------------------------
# Managed only from a browser session (ensure_user_context): an assistant holding an
# assistant token cannot reach these routes, so it can't mint itself more. Always
# registered, so the route inventory test sees one app; 404 while MCP is off.

class AssistantTokenCreate(BaseModel):
    name: str = Field(..., max_length=200)
    scopes: list[str] = Field(..., max_length=10)
    expires_days: int = 90


def _require_mcp_enabled():
    import mcp_flags
    if not mcp_flags.mcp_enabled():
        raise HTTPException(status_code=404, detail="Not Found")


@app.get("/api/assistant-tokens")
async def _list_assistant_tokens(user_id: str = Depends(ensure_user_context)):
    """The user's assistant tokens: names, access, dates and status. Never the token."""
    _require_mcp_enabled()
    import assistant_tokens
    return await run_in_threadpool(assistant_tokens.list_for, user_id)


@app.post("/api/assistant-tokens")
@limiter.limit("10/hour", key_func=_user_rate_limit_key)
async def _create_assistant_token(request: Request, body: AssistantTokenCreate,
                                  user_id: str = Depends(ensure_user_context)):
    """Create a token. This response is the only time the token itself is returned."""
    _require_mcp_enabled()
    import assistant_tokens
    return await run_in_threadpool(
        assistant_tokens.create, user_id, body.name, body.scopes, body.expires_days
    )


@app.delete("/api/assistant-tokens/{token_id}")
async def _revoke_assistant_token(token_id: str, user_id: str = Depends(ensure_user_context)):
    """Revoke a token. The next MCP request using it fails."""
    _require_mcp_enabled()
    import assistant_tokens
    return await run_in_threadpool(assistant_tokens.revoke, user_id, token_id)

# =============================================================================
# Configuration CRUD Endpoints
# =============================================================================

# LLM CRUD
@app.get("/api/llms")
async def _get_all_llms(user_id: str = Depends(ensure_user_context)):
    """Get all LLM configurations"""
    return get_all_llms()

@app.post("/api/llms")
async def _create_llm(config: LLMConfig, user_id: str = Depends(ensure_user_context)):
    """Create a new LLM configuration"""
    return create_llm(config)

@app.put("/api/llms/{llm_id}")
async def _update_llm(llm_id: str, config: LLMConfigUpdate, user_id: str = Depends(ensure_user_context)):
    """Update an LLM configuration"""
    return update_llm(llm_id, config)

@app.delete("/api/llms/{llm_id}")
async def _delete_llm(llm_id: str, user_id: str = Depends(ensure_user_context)):
    """Delete an LLM configuration"""
    return delete_llm(llm_id)

# Channel CRUD
@app.get("/api/channels")
async def _get_all_channels(user_id: str = Depends(ensure_user_context)):
    """Get all channel configurations"""
    return get_all_channels()

@app.post("/api/channels")
async def _create_channel(config: ChannelConfig, user_id: str = Depends(ensure_user_context)):
    """Create a new channel configuration"""
    return create_channel(config)

@app.put("/api/channels/{channel_id}")
async def _update_channel(channel_id: str, config: ChannelConfigUpdate, user_id: str = Depends(ensure_user_context)):
    """Update a channel configuration"""
    return update_channel(channel_id, config)

@app.delete("/api/channels/{channel_id}")
async def _delete_channel(channel_id: str, user_id: str = Depends(ensure_user_context)):
    """Delete a channel configuration"""
    return delete_channel(channel_id)

# Prompt CRUD
@app.get("/api/prompts")
async def _get_all_prompts(user_id: str = Depends(ensure_user_context)):
    """Get all prompt configurations with tags"""
    return get_all_prompts()

@app.post("/api/prompts")
async def _create_prompt(config: PromptConfig, user_id: str = Depends(ensure_user_context)):
    """Create a new prompt configuration"""
    return create_prompt(config)

@app.put("/api/prompts/{prompt_id}")
async def _update_prompt(prompt_id: str, config: PromptConfigUpdate, user_id: str = Depends(ensure_user_context)):
    """Update a prompt configuration"""
    return update_prompt(prompt_id, config)

@app.delete("/api/prompts/{prompt_id}")
async def _delete_prompt(prompt_id: str, user_id: str = Depends(ensure_user_context)):
    """Delete a prompt configuration"""
    return delete_prompt(prompt_id)

def _llm_config_summary(agent):
    """Describe an agent's LLM configuration for a client.

    Never return the LLM instance itself: FastAPI's encoder falls back to vars(),
    and its llm_selected dict holds the *decrypted* APIkey.
    """
    return {
        "success": True,
        "id": agent.llm_selected.get("id"),
        "name": agent.llm_selected.get("name"),
        "model": agent.llm_selected.get("model"),
    }

@app.get("/api/open-llm/{llm}")
async def _open_llm(llm: str, user_id: str = Depends(ensure_user_context)):
    """Validate that the selected LLM is usable.

    Agents are built per request inside rag_run.invoke() now, so nothing is retained
    here - this only surfaces a bad model or key at selection time rather than on the
    user's first Submit Prompt.
    """
    return _llm_config_summary(content_agent_create(llm))

@app.get("/api/open-brainstorm-agent/{llm}")
async def _open_brainstorm_agent(llm: str, user_id: str = Depends(ensure_user_context)):
    """Validate that the selected LLM is usable for brainstorming. Retains nothing."""
    return _llm_config_summary(brainstorm_agent_create(llm))

@app.post("/api/invoke-brainstorm-llm")
@limiter.limit(LLM_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _invoke_brainstorm_agent(request: Request, body: BrainstormRequest, user_id: str = Depends(ensure_user_context)):
    response = await brainstorm_agent_invoke(body)
    return response

@app.get("/api/open-story-creation-agent/{llm}")
async def _open_story_creation_agent(llm: str, user_id: str = Depends(ensure_user_context)):
    """Validate that the selected LLM is usable for story creation. Retains nothing."""
    return _llm_config_summary(story_creation_agent_create(llm))

@app.post("/api/invoke-story-creation-llm")
@limiter.limit(LLM_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _invoke_story_creation_agent(request: Request, body: StoryCreationRequest, user_id: str = Depends(ensure_user_context)):
    response = await story_creation_agent_invoke(body)
    return response

@app.get("/api/get-story-ideas")
async def _get_story_ideas(user_id: str = Depends(ensure_user_context)):
    return {"story_ideas": get_story_ideas()}

@app.post("/api/findYourVoice")
@limiter.limit(LLM_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _find_your_voice(request: Request, body: FindYourVoiceRequest, user_id: str = Depends(ensure_user_context)):
    """Analyse pasted writing samples and recommend a voice prompt (CORE-31)."""
    response = await find_your_voice_invoke(body)
    return response

@app.post("/api/brainstorm-idea")
@limiter.limit(LLM_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _brainstorm_idea(request: Request, body: IdeaBrainstormRequest, user_id: str = Depends(ensure_user_context)):
    """Brainstorm on a campaign idea using a custom prompt"""
    response = await idea_brainstorm_invoke(body)
    return response

@app.get("/api/brainstorm-content-snippets")
async def _get_brainstorm_content_snippets(idea_id: str = Query(..., description="Parent idea ID"), user_id: str = Depends(ensure_user_context)):
    """Get all brainstorm content snippets for a given campaign idea"""
    return get_brainstorm_content_snippets(idea_id)

@app.post("/api/voices")
async def _save_voice(body: SaveVoiceRequest, user_id: str = Depends(ensure_user_context)):
    return save_voice(body)

@app.get("/api/voices")
async def _get_voices(user_id: str = Depends(ensure_user_context)):
    return get_voices()

@app.put("/api/voices/{voice_id}")
async def _update_voice(voice_id: str, body: UpdateVoiceRequest, user_id: str = Depends(ensure_user_context)):
    return update_voice(voice_id, body)

@app.delete("/api/voices/{voice_id}")
async def _delete_voice(voice_id: str, user_id: str = Depends(ensure_user_context)):
    return delete_voice(voice_id)

@app.get("/api/projects/{project_id}/voice")
async def _get_project_voice(project_id: str, user_id: str = Depends(ensure_user_context)):
    """The voice a project's content is generated in, or {} if none is selected"""
    return get_project_voice(project_id)

@app.put("/api/projects/{project_id}/voice")
async def _set_project_voice(project_id: str, body: SetProjectVoiceRequest, user_id: str = Depends(ensure_user_context)):
    """Select (or clear, with a null voice_id) the voice a project generates in"""
    return set_project_voice(project_id, body)

class ProjectCreate(BaseModel):
    name: Optional[str] = Field(None, max_length=500)
    question_set: str = Field(..., max_length=200)
    story_idea_id: Optional[str] = Field(None, max_length=100)


@app.post("/api/projects")
async def _create_project(body: ProjectCreate, user_id: str = Depends(ensure_user_context)):
    """Add one campaign project (CORE-38). Unlike /api/persist-projects, which rewrites the
    whole list, this never touches another project, so two tabs or the web app and an
    assistant can't delete each other's. Pre-fills Generated Story from a story idea."""
    from project_creation import create_project
    return await run_in_threadpool(create_project, body.name, body.question_set, body.story_idea_id)


@app.post("/api/save-project")
async def _save_project(body: SaveProjectRequest, user_id: str = Depends(ensure_user_context)):
    """Save project survey data"""
    result = save_project_data(body.project_id, body.survey_type, body.survey_data, body.question_set)
    return result

@app.get("/api/get-project")
async def _get_project(id: str = Query(..., description="Project ID"), user_id: str = Depends(ensure_user_context)):
    """Get project data by ID"""
    result = get_project_data(id)
    return result

@app.get("/api/get-project-brainstorming-ideas")
async def get_project_brainstorming_ideas_route(project_id: str = Query(..., description="Project ID"), user_id: str = Depends(ensure_user_context)):
    return await get_project_brainstorming_ideas_endpoint(project_id, user_id)

@app.post("/api/save-project-brainstorming-ideas", response_model=SaveBrainstormIdeasResponse)
async def save_project_brainstorming_ideas_route(request: SaveBrainstormIdeasRequest, user_id: str = Depends(ensure_user_context)):
    return await save_project_brainstorming_ideas_endpoint(request, user_id)

@app.post("/api/generate-project-items", response_model=GenerateItemsResponse)
@limiter.limit(LLM_BATCH_RATE_LIMIT, key_func=_user_rate_limit_key)
async def generate_project_items_endpoint(request: Request, body: GenerateItemsRequest, user_id: str = Depends(ensure_user_context)):
    """Generate and merge project items from selected ideas.

    One LLM call per selected idea, so this gets the lower batch limit - and
    GenerateItemsRequest caps selected_ideas, without which a single request
    could ask for an unbounded number of generations. The body parameter is
    named 'body' rather than 'request' because slowapi requires the Starlette
    Request under that name."""
    return await process_generate_project_items(body)

@app.post("/api/save-business-survey")
async def _save_business_survey(body: SaveBusinessSurveyRequest, user_id: str = Depends(ensure_user_context)):
    """Save business survey data"""
    result = save_business_survey_data(body)
    return result

@app.get("/api/get-business-survey")
async def _get_business_survey(user_id: str = Depends(ensure_user_context)):
    """Get the business survey data"""
    result = get_business_survey_data()
    return result

@app.get("/api/check-item-llm-channel/{item_id}")
async def _check_item_for_llm_channel(item_id: str, user_id: str = Depends(ensure_user_context)):
    """Check what LLM and channel combinations are available for a specific item"""
    try:
        combinations = check_item_for_llm_channel(item_id)
        return {
            "success": True,
            "item_id": item_id,
            "combinations": combinations,
            "count": len(combinations)
        }
    except Exception as e:
        return {
            "success": False,
            "item_id": item_id,
            "error": str(e),
            "combinations": []
        }

@app.post("/api/register-user", response_model=RegisterUserResponse)
@limiter.limit("5/hour")
async def register_user_endpoint(request: Request, body: RegisterUserRequest):
    """Register a new user"""
    return await run_in_threadpool(register_user_db, body)

@app.post("/api/login-user", response_model=LoginUserResponse)
@limiter.limit("10/minute")
async def login_user_endpoint(request: Request, body: LoginUserRequest):
    """Login user authentication"""
    response = await run_in_threadpool(login_user_db, body)

    # If login successful and authenticated, the web frontend should create the JWT token
    # The backend just returns the user_id for the web to create the token
    return response

# ---- Plugin UI actions (CORE-20): buttons a plugin declares beside Help ----------

UI_ACTION_RATE_LIMIT = "10/hour"
UI_ACTION_LIMITED = "You've sent several of these recently. Please try again later."


def _ui_action_rate_limit_key(request: Request) -> str:
    """Per user *and* per action, so one plugin's button can't use up another's allowance."""
    params = request.path_params
    return f"{_user_rate_limit_key(request)}:action:{params.get('plugin')}/{params.get('action_id')}"


class UiActionSubmission(BaseModel):
    screen: Optional[str] = None
    values: dict[str, Any] = {}


@app.get("/api/plugin-ui/actions")
async def _get_plugin_ui_actions(user_id: str = Depends(ensure_user_context)):
    """The buttons plugins declared, for Web to draw. Empty when plugins are off."""
    actions = await run_in_threadpool(plugin_registry.get_ui_actions)
    return {"actions": [action.public() for action in actions]}


@app.post("/api/plugin-ui/actions/{plugin}/{action_id}")
@limiter.limit(UI_ACTION_RATE_LIMIT, key_func=_ui_action_rate_limit_key,
               error_message=UI_ACTION_LIMITED)
async def _submit_plugin_ui_action(request: Request, plugin: str, action_id: str,
                                   body: UiActionSubmission, user_id: str = Depends(ensure_user_context)):
    """Queue what the user entered for the plugin that declared the action (CORE-21).

    Success means queued, not delivered: the outbox retries the plugin, and its being
    down never changes what the user sees. 404 for an unknown action (or plugins off),
    422 with readable problems for values that don't fit the declaration.
    """
    action = await run_in_threadpool(plugin_registry.get_ui_action, plugin, action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="unknown_action")
    try:
        accepted = await run_in_threadpool(plugin_ui_submissions.submit, user_id, action,
                                           body.screen, body.values)
    except plugin_ui_actions.InvalidSubmission as e:
        raise HTTPException(status_code=422, detail={"problems": e.problems})
    except plugin_ui_submissions.NotDeliverable:
        raise HTTPException(status_code=503, detail="unavailable")
    return {"success": True, "submission_id": accepted.submission_id, "message": accepted.confirmation}


# ---- My Apps and app scanners (CORE-56, CORE-57, CORE-58) ---------------------
# Apps exist for the scanners app_scanner plugins offer, so every route but the list
# answers 404 when no such plugin is declared, and the list says available: false.
# That keeps a plain install exactly as it was: Web registers no page (CORE-61).

class AppAnswers(BaseModel):
    answers: dict


class ScannerSettingsUpdate(BaseModel):
    scanners: list[dict] = Field(..., max_length=50)


SCAN_RUN_RATE_LIMIT = "20/hour"


def _require_app_scanners():
    from plugins import app_scanner
    if not app_scanner.available():
        raise HTTPException(status_code=404, detail="Not Found")


@app.get("/api/apps")
async def _list_apps(user_id: str = Depends(ensure_user_context)):
    """The user's apps with their last scan, and whether My Apps is available at all."""
    from plugins import app_scanner
    if not app_scanner.available():
        return {"available": False, "apps": []}
    import apps
    return {"available": True, "apps": await run_in_threadpool(apps.list_apps)}


@app.get("/api/apps/survey-questions")
async def _app_survey_questions(user_id: str = Depends(ensure_user_context)):
    _require_app_scanners()
    import apps
    return await run_in_threadpool(apps.survey_questions)


@app.get("/api/app-folders")
@limiter.limit("60/minute", key_func=_user_rate_limit_key)
async def _browse_app_folders(request: Request, path: Optional[str] = None,
                              user_id: str = Depends(ensure_user_context)):
    """📁 Browse… for the App survey's folder path (CORE-70). The app-scanner plugins
    list the folders; core can't see the disk. Limited per user: each click is a
    plugin call."""
    _require_app_scanners()
    from plugins import app_scanner
    return await run_in_threadpool(app_scanner.browse_folders, user_id, path)


@app.post("/api/apps")
async def _create_app(body: AppAnswers, user_id: str = Depends(ensure_user_context)):
    _require_app_scanners()
    import apps
    return await run_in_threadpool(apps.create_app, body.answers)


@app.get("/api/apps/{app_id}")
async def _get_app(app_id: str, user_id: str = Depends(ensure_user_context)):
    _require_app_scanners()
    import apps
    return await run_in_threadpool(apps.get_app, app_id)


@app.put("/api/apps/{app_id}")
async def _update_app(app_id: str, body: AppAnswers, user_id: str = Depends(ensure_user_context)):
    _require_app_scanners()
    import apps
    return await run_in_threadpool(apps.update_app, app_id, body.answers)


@app.delete("/api/apps/{app_id}")
async def _delete_app(app_id: str, user_id: str = Depends(ensure_user_context)):
    _require_app_scanners()
    import apps
    return await run_in_threadpool(apps.delete_app, app_id, user_id)


@app.get("/api/app-scanners")
async def _get_app_scanners(user_id: str = Depends(ensure_user_context)):
    """Every scanner the app_scanner plugins offer this user (CORE-57). Names none itself."""
    _require_app_scanners()
    from plugins import app_scanner
    return {"timezone": app_scanner.install_timezone(),
            "scanners": await run_in_threadpool(app_scanner.catalogue_for, user_id)}


@app.get("/api/apps/{app_id}/scanners")
async def _get_app_scanner_settings(app_id: str, user_id: str = Depends(ensure_user_context)):
    _require_app_scanners()
    from plugins import app_scanner
    return await run_in_threadpool(app_scanner.scanner_settings, user_id, app_id)


@app.put("/api/apps/{app_id}/scanners")
async def _save_app_scanner_settings(app_id: str, body: ScannerSettingsUpdate,
                                     user_id: str = Depends(ensure_user_context)):
    """Save the Scanners tab, then start a run for each scanner with Run now ticked."""
    _require_app_scanners()
    from plugins import app_scanner
    return await run_in_threadpool(app_scanner.save_settings, user_id, app_id, body.scanners)


@app.post("/api/apps/{app_id}/scanners/{plugin_name}/{scanner_id}/run")
@limiter.limit(SCAN_RUN_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _run_app_scanner(request: Request, app_id: str, plugin_name: str, scanner_id: str,
                           user_id: str = Depends(ensure_user_context)):
    """▶ Run now (CORE-58). The scan itself is asynchronous: this returns the queued run."""
    _require_app_scanners()
    from plugins import app_scanner
    return await run_in_threadpool(app_scanner.start_run, user_id, app_id,
                                   app_scanner.full_id(plugin_name, scanner_id))


@app.get("/api/apps/{app_id}/results")
async def _get_app_results(app_id: str, user_id: str = Depends(ensure_user_context)):
    """Per scanner: the last run and the last successful run's findings (🆕 marked)."""
    _require_app_scanners()
    import apps
    import scans

    def results():
        apps.get_app(app_id)  # 404 for an app that isn't this user's
        conn = apps._connect()
        try:
            out = scans.latest_results(conn, app_id)
            return out
        finally:
            conn.close()
    return {"scanners": await run_in_threadpool(results)}


@app.get("/api/apps/{app_id}/runs")
async def _list_app_runs(app_id: str, scanner: Optional[str] = Query(None, max_length=110),
                         user_id: str = Depends(ensure_user_context)):
    _require_app_scanners()
    import apps
    import scans

    def runs():
        apps.get_app(app_id)
        conn = apps._connect()
        try:
            out = scans.list_runs(conn, app_id, scanner)
            return out
        finally:
            conn.close()
    return {"runs": await run_in_threadpool(runs)}


@app.get("/api/runs/{run_id}")
async def _get_run(run_id: str, user_id: str = Depends(ensure_user_context)):
    """One run with its findings, timeline and saved reading. Runs are per-user: another
    user's id is a 404. `plain_summary` is "What happened" without an AI model (CORE-63)."""
    _require_app_scanners()
    import apps
    import scan_wording
    import scans
    from plugins import app_scanner

    def run():
        conn = apps._connect()
        try:
            out = scans.run_with_findings(conn, run_id)
            return out
        finally:
            conn.close()
    found = await run_in_threadpool(run)
    if found is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    scanner = await run_in_threadpool(app_scanner.find_scanner, user_id, found["scanner"])
    found["plain_summary"] = scan_wording.plain_summary(found, scanner)
    return found


@app.get("/api/runs/{run_id}/output")
async def _get_run_output(run_id: str, user_id: str = Depends(ensure_user_context)):
    """The scanner's own output for a run (CORE-62): cleaned, masked plain text."""
    _require_app_scanners()
    import apps
    import scans

    def output():
        conn = apps._connect()
        try:
            if scans.get_run(conn, run_id) is None:
                return None
            return scans.get_output(conn, run_id) or {"text": "", "cut": False, "updated_at": None}
        finally:
            conn.close()
    found = await run_in_threadpool(output)
    if found is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    return found


class ExplainRunRequest(BaseModel):
    again: bool = False


@app.post("/api/runs/{run_id}/explain")
@limiter.limit(LLM_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _explain_run(request: Request, run_id: str, body: Optional[ExplainRunRequest] = None,
                       user_id: str = Depends(ensure_user_context)):
    """What happened (CORE-63): the saved plain-words reading of a finished run, or a new
    one from the user's own AI model (saved). 409 no_llm / not_finished; 502 llm_failed."""
    _require_app_scanners()
    import scan_explain
    return await scan_explain.explain_run(user_id, run_id, again=bool(body and body.again))


@app.post("/api/runs/{run_id}/findings/{fingerprint}/explain")
@limiter.limit(LLM_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _explain_finding(request: Request, run_id: str, fingerprint: str,
                           user_id: str = Depends(ensure_user_context)):
    """💡 Explain this (CORE-60): one finding in plain words, with a prompt for the user's
    builder. Not stored."""
    _require_app_scanners()
    import scan_explain
    return await scan_explain.explain_finding(user_id, run_id, fingerprint)


# ---- the app page (CORE-64) ---------------------------------------------------

class ScannerChange(BaseModel):
    enabled: Optional[bool] = None
    options: Optional[dict] = None
    schedule: Optional[dict] = None
    run_now: bool = False


@app.get("/api/apps/{app_id}/board")
async def _get_app_board(app_id: str, user_id: str = Depends(ensure_user_context)):
    """The app page in one call: the summary card, the overall line, one plain-words row
    per turned-on scanner, and the checks that could be turned on."""
    _require_app_scanners()
    from plugins import app_scanner
    return await run_in_threadpool(app_scanner.board, user_id, app_id)


@app.put("/api/apps/{app_id}/scanners/{plugin_name}/{scanner_id}")
async def _save_one_scanner(app_id: str, plugin_name: str, scanner_id: str, body: ScannerChange,
                            user_id: str = Depends(ensure_user_context)):
    """One scanner's settings: 🗓 sends a schedule, ⚙️ options or enabled. Same checks and
    plugin events as the bulk save."""
    _require_app_scanners()
    from plugins import app_scanner
    change = body.model_dump(exclude_none=True)
    return await run_in_threadpool(app_scanner.save_one, user_id, app_id,
                                   app_scanner.full_id(plugin_name, scanner_id), change)


@app.post("/api/apps/{app_id}/recommended")
@limiter.limit(SCAN_RUN_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _turn_on_recommended(request: Request, app_id: str, user_id: str = Depends(ensure_user_context)):
    """✨ Turn on the recommended checks: every scanner this app can use, with its defaults,
    started now."""
    _require_app_scanners()
    from plugins import app_scanner
    return await run_in_threadpool(app_scanner.turn_on_recommended, user_id, app_id)


@app.post("/api/apps/{app_id}/run-all")
@limiter.limit(SCAN_RUN_RATE_LIMIT, key_func=_user_rate_limit_key)
async def _run_all_scanners(request: Request, app_id: str, user_id: str = Depends(ensure_user_context)):
    """▶ Run all: every turned-on scanner that's ready and not already running."""
    _require_app_scanners()
    from plugins import app_scanner
    return await run_in_threadpool(app_scanner.run_all, user_id, app_id)


# The plugin service API (/api/plugin/v1): plugins calling back with their own token.
# Always mounted; every route answers 401 unless plugins are enabled and the token is
# valid (plugins/service_api.py).
app.include_router(build_plugin_router(limiter))

# OAuth sign-in for remote MCP clients (CORE-43). The metadata and /oauth/* routes are
# public by necessity and rate-limited per IP; the two /api/oauth/* routes Web calls for
# the consent screen take ensure_user_context. All 404 unless AFTERCARE_MCP_OAUTH_ENABLED.
import mcp_oauth
app.include_router(mcp_oauth.build_router(limiter, _rate_limit_key, ensure_user_context))

REDEEM_INVALID = "This link is invalid or has expired."
REDEEM_DONE = "Done — you can log in now."
REDEEM_MORE = "Done. Before you can log in, your account still needs:"

@app.post("/api/holds/redeem", response_model=RedeemHoldResponse)
@limiter.limit("10/minute")
async def redeem_hold_endpoint(request: Request, body: RedeemHoldRequest):
    """Lift one hold with a single-use link token (plugins/redemption.py).

    Public on purpose, like register and login: the person opening an emailed link
    has no token yet, because the hold is what stops them logging in. It is listed in
    PUBLIC_ROUTES (tests/test_route_auth.py) and rate-limited per IP. Unknown,
    expired and used tokens all get the same answer. Redeeming does not log anyone in.
    The messages are generic on purpose: core does not know what a hold means.
    """
    if not plugins.enabled():
        return RedeemHoldResponse(success=False, message=REDEEM_INVALID)
    result = await run_in_threadpool(redeem_hold_link, body.token)
    if not result.ok:
        return RedeemHoldResponse(success=False, message=REDEEM_INVALID)
    remaining = [HoldInfo(**h) for h in result.remaining_holds]
    return RedeemHoldResponse(
        success=True,
        message=REDEEM_MORE if remaining else REDEEM_DONE,
        remaining_holds=remaining,
    )

RESEND_EXPIRED = "This request has expired. Please log in again."
RESEND_LIMITED = ("You've asked for several links recently. Please check your inbox and spam "
                  "folder, or try again tomorrow.")
RESEND_UNAVAILABLE = "Sending a new link isn't available right now."

@app.post("/api/holds/resend-link", response_model=ResendHoldLinkResponse)
@limiter.limit("5/minute")
async def resend_hold_link_endpoint(request: Request, body: ResendHoldLinkRequest):
    """Mint a fresh link for one of a held account's holds and have its plugin send it.

    Public on purpose: the person is held, so they have no session token. What they
    have instead is a 15-minute hold session from a correct-password login
    (plugins/resend.py), which this route accepts and nothing else does. Listed in
    PUBLIC_ROUTES (tests/test_route_auth.py), rate-limited per IP here and per account
    in resend.reissue().
    """
    if not plugins.enabled():
        return ResendHoldLinkResponse(success=False, message=RESEND_EXPIRED)
    result = await run_in_threadpool(hold_resend.reissue, body.hold_session, body.hold)
    if result.status == hold_resend.SENT:
        return ResendHoldLinkResponse(success=True, message=f"We've sent a new link to {result.masked_email}.")
    message = {
        hold_resend.LIMITED: RESEND_LIMITED,
        hold_resend.UNAVAILABLE: RESEND_UNAVAILABLE,
    }.get(result.status, RESEND_EXPIRED)
    return ResendHoldLinkResponse(success=False, message=message)

# SECURITY NOTE: The following administrative endpoints have been removed for security:
# - /api/recreate-users-table - Could delete all user data (no authentication)
# - /api/init-user-database/{user_id} - Could create arbitrary user databases (no authentication)
# - /api/set-current-user/{user_id} - Could enable user impersonation (no authentication)
# - /api/current-user - Reported session state with no authentication (no authentication)
#
# recreate_users_table() has since been deleted outright - it dropped the users table and
# reissued every id, which orphans each db/users/<user_id>.sqlite, since those files are
# named by user id. The remaining two functions are still used internally:
# init_user_database is called automatically during user registration, and
# set_current_user is called automatically via JWT authentication in ensure_user_context.
# The users table itself is created by scripts/create_user_database.py at setup, and
# re-created if absent by init_users_table() on register/login.
#
# /api/current-user was deleted rather than given the ensure_user_context dependency
# every other /api route has. Authenticating it would have made it echo back the
# user_id from the token the caller just presented - no information they did not
# already hold - so there was nothing left worth exposing. Nothing called it: not Web,
# not the Content Editor JS, not QualityAssurance. get_current_user() itself is still
# used below, inside ensure_user_context. tests/test_route_auth.py now asserts that
# every /api route carries the dependency, so the next endpoint added without it fails
# the suite instead of going unnoticed.

if __name__ == "__main__":
    # reload is dev-only and off by default. This same entry point is what supervisord
    # runs in the container (`uv run python src/main.py`), so a hardcoded reload=True
    # shipped the file-watcher and its worker-respawn path into every published image.
    # DEBUG is the switch llm.py, rag_run.py and generate_project_items.py already read.
    # Note run-web-debug.ps1 does not come through here - it launches the uvicorn CLI
    # with its own --reload --reload-dir src, so local debugging is unaffected.
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=int(os.environ.get("AFTERCARE_BACKEND_PORT", "8000")),
        reload=os.environ.get("DEBUG", "").lower() in ("true", "1", "yes"),
    )