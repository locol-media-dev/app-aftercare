"""Assistant access tokens under /api/v2/assistant-tokens (CORE-34; moved in step 9).

Managed only from a browser session (ensure_user_context): an assistant holding an
assistant token can't reach these routes, so it can't mint itself more. Always
registered, so the route inventory test sees one app; 404 while MCP is off.

- GET    /api/v2/assistant-tokens              names, access, dates, status; never the token
- POST   /api/v2/assistant-tokens              {name, scopes, expires_days}: the only time
                                               the token itself is returned
- DELETE /api/v2/assistant-tokens/{token_id}   revoke; the next MCP request with it fails
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

CREATE_LIMIT = "10/hour"


class AssistantTokenCreate(BaseModel):
    name: str = Field(..., max_length=200)
    scopes: list[str] = Field(..., max_length=10)
    expires_days: int = 90


def _require_mcp_enabled():
    import mcp_flags
    if not mcp_flags.mcp_enabled():
        raise HTTPException(status_code=404, detail="Not Found")


def build_router(*, limiter, ensure_user_context, user_key) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["assistants"])

    @router.get("/assistant-tokens")
    async def list_tokens(user_id: str = Depends(ensure_user_context)):
        _require_mcp_enabled()
        import assistant_tokens
        return await run_in_threadpool(assistant_tokens.list_for, user_id)

    @router.post("/assistant-tokens")
    @limiter.limit(CREATE_LIMIT, key_func=user_key)
    async def create_token(request: Request, body: AssistantTokenCreate,
                           user_id: str = Depends(ensure_user_context)):
        _require_mcp_enabled()
        import assistant_tokens
        return await run_in_threadpool(assistant_tokens.create, user_id, body.name, body.scopes,
                                       body.expires_days)

    @router.delete("/assistant-tokens/{token_id}")
    async def revoke_token(token_id: str, user_id: str = Depends(ensure_user_context)):
        _require_mcp_enabled()
        import assistant_tokens
        return await run_in_threadpool(assistant_tokens.revoke, user_id, token_id)

    return router
