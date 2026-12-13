"""D3 drafting over HTTP: /api/v2/projects/{project_id}/... (04a §5).

Replaces the original's /api/generate-project-items, /api/llm-invoke/,
/api/persist-content/, /api/get-history/ and /api/check-item-llm-channel/{id}
(E-022 … E-026), with no compatibility shims. Everything is decided in
domains/drafting/service.py; this module only maps HTTP to it.
"""
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from domains.drafting import public as drafting


class GenerateDraftsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idea_ids: List[str] = Field(..., min_length=1, max_length=drafting.MAX_IDEAS_PER_BATCH)
    voice_id: Optional[str] = None


class ReviseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruction: str = Field(..., min_length=1, max_length=20_000)
    # Required (DRAFT-API-001): the version the editor shows, so a re-prompt from an old
    # copy is refused (409). null only when the idea has no draft yet.
    base_version_id: Optional[str] = Field(...)
    template_id: Optional[str] = None
    llm_id: Optional[str] = None


class SaveDraftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    html: str = Field(..., min_length=1, max_length=200_000)
    delta: Optional[list] = None
    base_version_id: Optional[str] = Field(...)


def _result(r: dict) -> dict:
    version = r.pop("version", None)
    return {**r, "version": version.to_dict() if version else None}


def build_router(*, limiter, ensure_user_context, user_key, llm_limit: str,
                 batch_limit: str) -> APIRouter:
    """The slowapi limiter and the auth dependency live in main.py; passing them in keeps
    this module importable without main (and without a cycle)."""
    router = APIRouter(prefix="/api/v2/projects/{project_id}", tags=["drafting"])

    @router.post("/drafts:generate")
    @limiter.limit(batch_limit, key_func=user_key)
    async def generate_drafts(request: Request, project_id: str, body: GenerateDraftsBody,
                              user_id: str = Depends(ensure_user_context)):
        """Draft up to 25 ideas, one model call each, from saved data only."""
        results = await drafting.draft_batch(project_id, body.idea_ids, body.voice_id)
        out = [_result(r) for r in results]
        return {"results": out,
                "drafted": sum(1 for r in out if r["status"] == "drafted"),
                "failed": sum(1 for r in out if r["status"] != "drafted")}

    @router.get("/ideas/{idea_id}/draft")
    def get_current(project_id: str, idea_id: str, user_id: str = Depends(ensure_user_context)):
        """The idea's current draft: its newest version. 404 `no_draft` when it has none."""
        from fastapi import HTTPException
        drafting.require_idea(project_id, idea_id)
        version = drafting.current(project_id, idea_id)
        if version is None:
            raise HTTPException(status_code=404, detail={"code": "no_draft",
                                                         "message": "This idea has no draft yet."})
        return version.to_dict()

    @router.get("/ideas/{idea_id}/drafts")
    def get_history(project_id: str, idea_id: str,
                    limit: int = Query(20, ge=1, le=100), cursor: Optional[str] = None,
                    user_id: str = Depends(ensure_user_context)):
        """Every version, newest first, paged. No stored prompt context (DRAFT-FR-012)."""
        versions, next_cursor = drafting.history(project_id, idea_id, limit, cursor)
        return {"items": [v.to_dict() for v in versions], "next_cursor": next_cursor}

    @router.post("/ideas/{idea_id}/drafts:revise")
    @limiter.limit(llm_limit, key_func=user_key)
    async def revise_draft(request: Request, project_id: str, idea_id: str, body: ReviseBody,
                           user_id: str = Depends(ensure_user_context)):
        """Re-prompt from the version the editor shows (409 `stale_version` if it isn't
        current any more), in the project's voice."""
        version = await drafting.revise(project_id, idea_id, prompt_text=body.instruction,
                                        base_version_id=body.base_version_id,
                                        template_id=body.template_id, llm_id=body.llm_id)
        return version.to_dict()

    @router.post("/ideas/{idea_id}/drafts", status_code=201)
    def save_draft(project_id: str, idea_id: str, body: SaveDraftBody,
                   user_id: str = Depends(ensure_user_context)):
        """Save the editor's text as the newest version (409 `stale_version` when
        base_version_id isn't the current one)."""
        version = drafting.save_manual(project_id, idea_id, html=body.html, delta=body.delta,
                                       base_version_id=body.base_version_id)
        return version.to_dict()

    return router
