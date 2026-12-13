"""G1 account self-service under /api/v2/account (04a §5, API-GAP-28).

- GET    /api/v2/account               {id, username, email, created_at, last_login}
- PATCH  /api/v2/account/password      {current_password, new_password} -> 204
- PATCH  /api/v2/account/email         {password, email} -> the account
- POST   /api/v2/account:export        {password} -> everything stored, as a JSON download
- DELETE /api/v2/account               {password} -> 204; the account is gone
- GET/PUT /api/v2/account/start-page   {start_page: home | hot_list} (CORE-47)

Every change re-asks for the password (403 password_incorrect) and is limited per user
(ACCOUNT_LIMIT), which also bounds guessing through these routes. Register, login and
holds keep their unversioned public paths (GEN-API-011).
"""
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from domains.identity import public as identity

ACCOUNT_LIMIT = "5/hour"


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(..., max_length=1000)
    new_password: str = Field(..., max_length=1000)


class EmailChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(..., max_length=1000)
    email: str = Field(..., max_length=1000)


class PasswordOnly(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(..., max_length=1000)


class StartPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_page: Literal["home", "hot_list"]


def build_router(*, limiter, ensure_user_context, user_key) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["account"])

    @router.get("/account")
    async def get_account(user_id: str = Depends(ensure_user_context)):
        return await run_in_threadpool(identity.get_account, user_id)

    @router.patch("/account/password", status_code=204)
    @limiter.limit(ACCOUNT_LIMIT, key_func=user_key)
    async def change_password(request: Request, body: PasswordChange,
                              user_id: str = Depends(ensure_user_context)):
        """403 password_incorrect, 422 invalid_password. Other sessions stay signed in
        until their token expires (domains/identity/service.py)."""
        await run_in_threadpool(identity.change_password, user_id, body.current_password, body.new_password)
        return Response(status_code=204)

    @router.patch("/account/email")
    @limiter.limit(ACCOUNT_LIMIT, key_func=user_key)
    async def change_email(request: Request, body: EmailChange,
                           user_id: str = Depends(ensure_user_context)):
        return await run_in_threadpool(identity.change_email, user_id, body.password, body.email)

    @router.post("/account:export")
    @limiter.limit(ACCOUNT_LIMIT, key_func=user_key)
    async def export_account(request: Request, body: PasswordOnly,
                             user_id: str = Depends(ensure_user_context)):
        """Everything stored for the account, LLM keys masked. A POST because it needs
        the password, and a download so a browser saves it."""
        data = await run_in_threadpool(identity.export_account, user_id, body.password)
        return JSONResponse(data, headers={
            "Content-Disposition": 'attachment; filename="app-aftercare-export.json"',
            "Cache-Control": "no-store"})

    @router.delete("/account", status_code=204)
    @limiter.limit(ACCOUNT_LIMIT, key_func=user_key)
    async def close_account(request: Request, body: PasswordOnly,
                            user_id: str = Depends(ensure_user_context)):
        """Delete the account and everything in it. Cannot be undone."""
        await run_in_threadpool(identity.close_account, user_id, body.password)
        return Response(status_code=204)

    @router.get("/account/start-page")
    async def get_start_page(user_id: str = Depends(ensure_user_context)):
        """The screen this user lands on after logging in (CORE-47): home or hot_list."""
        return await run_in_threadpool(identity.get_start_page)

    @router.put("/account/start-page")
    async def set_start_page(body: StartPage, user_id: str = Depends(ensure_user_context)):
        return await run_in_threadpool(identity.set_start_page, body.start_page)

    return router
