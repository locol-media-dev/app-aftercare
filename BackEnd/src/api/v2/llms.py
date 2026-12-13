"""D7 LLM configuration over HTTP: /api/v2/llms, /api/v2/llm-selection and
/api/v2/llm-providers (04a §5).

Replaces /api/llms, /api/get-llms/, /api/llm-selection, /api/llm-providers,
/api/open-llm/{llm} and /api/open-brainstorm-agent/{llm} (E-004, E-014, E-028,
E-043 … E-050) with no compatibility shims. The two "open" routes built an agent to
check a configuration and said nothing useful; POST /llms/{id}:test replaces them by
actually asking the model, without saving anything (LLM-API-001).
Keys are only ever returned masked.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from domains.llm import public as llms


class LLMBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(..., min_length=1, max_length=200)
    name: str = Field(..., min_length=1, max_length=200)
    APIstyle: str = Field(..., max_length=50)
    APIkey: Optional[str] = Field(None, max_length=5000)
    APIurl: Optional[str] = Field(None, max_length=2000)
    model: Optional[str] = Field(None, max_length=200)


class LLMPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    APIstyle: Optional[str] = Field(None, max_length=50)
    APIkey: Optional[str] = Field(None, max_length=5000)
    APIurl: Optional[str] = Field(None, max_length=2000)
    model: Optional[str] = Field(None, max_length=200)


class LLMTestBody(BaseModel):
    """Fields to try instead of the stored ones. Nothing is saved."""
    model_config = ConfigDict(extra="forbid")
    APIstyle: Optional[str] = Field(None, max_length=50)
    APIkey: Optional[str] = Field(None, max_length=5000)
    APIurl: Optional[str] = Field(None, max_length=2000)
    model: Optional[str] = Field(None, max_length=200)


class SelectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    llm_id: str = Field(..., min_length=1, max_length=200)


def build_router(*, limiter, ensure_user_context, user_key, llm_limit: str) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["llms"])

    @router.get("/llms")
    async def list_llms(include_providers: bool = False, user_id: str = Depends(ensure_user_context)):
        """{items}: the user's LLM rows, keys masked. ?include_providers=true adds the
        provider-plugin LLMs they can use right now (CORE-53), as the editor's list does."""
        items = await run_in_threadpool(llms.list_llms)
        if include_providers:
            from plugins.llm_provider import provided_llms
            for provider in await run_in_threadpool(provided_llms, user_id):
                if provider.get("usable"):
                    items += [{"id": m["id"], "name": m["label"], "model": m["model"],
                               "provided_by": provider.get("name")} for m in provider["models"]]
        return {"items": items}

    @router.post("/llms", status_code=201)
    def create_llm(body: LLMBody, user_id: str = Depends(ensure_user_context)):
        return llms.create_llm(body.model_dump())

    @router.get("/llms/{llm_id}")
    def get_llm(llm_id: str, user_id: str = Depends(ensure_user_context)):
        return llms.get_llm(llm_id)

    @router.patch("/llms/{llm_id}")
    def update_llm(llm_id: str, body: LLMPatch, user_id: str = Depends(ensure_user_context)):
        return llms.update_llm(llm_id, body.model_dump(exclude_unset=True))

    @router.delete("/llms/{llm_id}", status_code=204)
    def delete_llm(llm_id: str, user_id: str = Depends(ensure_user_context)):
        llms.delete_llm(llm_id)
        return Response(status_code=204)

    @router.post("/llms/{llm_id}:test")
    @limiter.limit(llm_limit, key_func=user_key)
    async def test_llm(request: Request, llm_id: str, body: Optional[LLMTestBody] = None,
                       user_id: str = Depends(ensure_user_context)):
        """Ask the LLM for a one-word reply, with any fields given tried in place of the
        stored ones. Saves nothing. 502 llm_unreachable / llm_rejected / llm_error."""
        return await llms.test_llm(llm_id, body.model_dump(exclude_unset=True) if body else None)

    @router.get("/llm-selection")
    async def get_selection(user_id: str = Depends(ensure_user_context)):
        """Which LLM the pipeline uses for this user (CORE-23, CORE-53). Never returns a key."""
        from llm_selection import get_selection as _get
        # May ask a provider plugin for its status (up to 3 s), so off the event loop.
        return await run_in_threadpool(_get)

    @router.put("/llm-selection")
    async def set_selection(body: SelectionBody, user_id: str = Depends(ensure_user_context)):
        """Choose the LLM the pipeline uses: one of the user's rows, or one a provider offers."""
        from llm_selection import set_selection as _set
        return await run_in_threadpool(_set, body.llm_id)

    @router.get("/llm-providers")
    async def providers(user_id: str = Depends(ensure_user_context)):
        """LLMs offered to this user by provider plugins, with each provider's status."""
        from plugins.llm_provider import provided_llms
        return {"providers": await run_in_threadpool(provided_llms, user_id)}

    return router
