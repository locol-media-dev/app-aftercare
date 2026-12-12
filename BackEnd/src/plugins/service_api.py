"""The plugin service API: how a plugin calls core back. Routes under /api/plugin/v1/.

A plugin authenticates with `Authorization: Bearer <token>`, where the token is the
contents of its `api_token_file` (plugins.yaml). That makes a plugin a second kind of
principal next to users, and a deliberately small one:

- it never gets a user identity or a user token (Web is the only token minter,
  docs/jwt.md §4);
- the hold routes touch the shared `users` and `account_holds` tables only: no
  per-user database, no survey answers, drafts or LLM config (CLAUDE.md §4.2);
- it may place, lift and mint redeem links only for holds listed in its own
  `owns_holds`. Anything else is a 403, logged.
- one exception, for app_scanner plugins only (CORE-58): reporting on a scan run
  core issued to *this* plugin writes that run's rows in its owner's database, with
  that user pinned for the call (plugins/app_scanner.py). Nothing else per-user is
  reachable, and a run id that isn't the caller's is a 404.

Routes:
    GET    /holds/{hold}/users?limit=&cursor=          users holding `hold`, oldest first
    GET    /users/{user_id}                              one user and their holds
    PUT    /users/{user_id}/holds/{hold}   {message}     place a hold
    DELETE /users/{user_id}/holds/{hold}                 lift it (emits user.hold.lifted)
    POST   /users/{user_id}/holds/{hold}/redeem-links    fresh redeem link ("resend")
    DELETE /users/{user_id}                              delete a never-admitted account (opt-in)

  app_scanner plugins only (CORE-57, CORE-58; any other plugin gets 403):
    GET    /app-scanner/schedules?limit=&cursor=         schedules for this plugin's scanners
    POST   /users/{user_id}/apps/{app_id}/scanners/{scanner}/scans   a scheduled run
    PUT    /scans/{run_id}/status   {status, message, step?, progress?, output?}
                                     running (again, with a step: CORE-62) | skipped | failed | cancelled
    PUT    /scans/{run_id}/result   {summary, findings, truncated, scanner_version, message, output?}

The routes are always registered. With plugins disabled, or without a valid token,
every one answers 401, so the route inventory (tests/test_route_auth.py) sees the
same app in every edition. Each route is rate-limited per plugin (120/minute), keyed
by plugin name, never by the token. Responses carry X-Aftercare-Contract-Version (success,
401, 403, 404 and 400; not FastAPI's own 422 or slowapi's 429), so a plugin can detect
a contract mismatch at runtime.

These routes are meant for in-cluster callers. The cloud ingress publishes /api to the
internet, so k8s/05-ingress.yaml denies /api/plugin/ there as well: token-protected
*and* not exposed.
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

import holds
import plugins
import shared_db
from plugins import app_scanner, registry
from plugins.contract import PLUGIN_CONTRACT_VERSION
from plugins.redemption import mint

PREFIX = "/api/plugin/v1"
RATE_LIMIT = "120/minute"
CONTRACT_HEADER = "X-Aftercare-Contract-Version"

_bearer = HTTPBearer(auto_error=False)


# ---- auth -------------------------------------------------------------------

def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401, detail="invalid_plugin_token",
        headers={"WWW-Authenticate": "Bearer", CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION},
    )


def ensure_plugin_client(
    response: Response,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> registry.Plugin:
    """Resolve the calling plugin from its bearer token, or refuse with 401.

    The token is compared against every plugin's in constant time (registry.resolve_token).
    """
    response.headers[CONTRACT_HEADER] = PLUGIN_CONTRACT_VERSION
    if not plugins.enabled() or credentials is None:
        raise _unauthorized()
    plugin = registry.resolve_token(credentials.credentials)
    if plugin is None:
        raise _unauthorized()
    return plugin


def plugin_rate_limit_key(request: Request) -> str:
    """slowapi key: the calling plugin's name if its token is valid, else 'unknown'.

    Never the token itself: slowapi keeps keys in memory and may log them.
    """
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else ""
    plugin = registry.resolve_token(token) if plugins.enabled() else None
    return f"plugin:{plugin.name}" if plugin else "plugin:unknown"


def _require_owned(plugin: registry.Plugin, hold: str) -> None:
    if hold not in plugin.owns_holds:
        print(f"[PLUGINS] service api: {plugin.name} refused for hold it does not own "
              f"({hold[:64]!r})")
        raise HTTPException(status_code=403, detail="hold_not_owned",
                            headers={CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION})


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=404, detail=detail,
                         headers={CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION})


# ---- models -----------------------------------------------------------------

class PluginUser(BaseModel):
    user_id: str
    username: str
    email: str
    created_at: str


class HeldUser(PluginUser):
    held_since: str


class HeldUsersPage(BaseModel):
    users: list[HeldUser]
    next_cursor: Optional[str] = None


class PluginHold(BaseModel):
    name: str
    owner: str
    message: str
    created_at: str


class PluginUserDetail(PluginUser):
    holds: list[PluginHold]


class PlaceHoldRequest(BaseModel):
    message: str = ""


class HoldChange(BaseModel):
    user_id: str
    hold: str
    changed: bool        # False when the hold was already in the requested state


class AccountDeleted(BaseModel):
    user_id: str
    deleted: bool


class RedeemLinkRequest(BaseModel):
    ttl_hours: int = Field(default=48, ge=1, le=168)


class RedeemLink(BaseModel):
    user_id: str
    hold: str
    url: str
    ttl_hours: int


class ScheduledRunRequest(BaseModel):
    trigger: Literal["schedule"] = "schedule"


class ScheduledRun(BaseModel):
    run_id: str
    target: dict = Field(description="The app's current target (scan.requested's `target`).")
    options: dict


class ScheduleEntry(BaseModel):
    user_id: str
    app_id: str
    scanner: str
    schedule: dict = Field(description="{kind: daily|weekly, time: HH:MM, day?: mon..sun}, in the install's TZ.")


class SchedulesPage(BaseModel):
    schedules: list[ScheduleEntry]
    next_cursor: Optional[str] = None


OUTPUT_DESCRIPTION = ("Contract 1.5 (CORE-62). The scanner's console output so far, as plain text, with "
                      "secrets already masked by the plugin. Each call replaces what's stored. Core keeps "
                      "the last 64 KB, strips control characters, masks common key shapes again, and shows "
                      "it only as plain text. More than 1 MB in one call is a 422.")


class ScanStatusReport(BaseModel):
    status: Literal["running", "skipped", "failed", "cancelled"]
    message: str = Field("", max_length=1000, description="Plain text shown to the user (one line; 300 characters kept). "
                                                          "For failed, say what went wrong in plain words.")
    step: Optional[str] = Field(None, max_length=120,
                                description="Contract 1.5 (CORE-62). What the scan is doing now, in plain words "
                                            "(\"Downloading the checks (first time only)\"). Report `running` again "
                                            "with a new step at each stage; a new label starts a timeline entry.")
    progress: Optional[int] = Field(None, ge=0, le=100,
                                    description="Contract 1.5. Percent through the current step, only when the "
                                                "scanner can really tell.")
    output: Optional[str] = Field(None, max_length=1024 * 1024, description=OUTPUT_DESCRIPTION)


class Finding(BaseModel):
    """One problem a scanner found. Never a secret value, a code snippet or response content."""
    severity: Literal["critical", "high", "medium", "low", "info"]
    title: str = Field(min_length=1, max_length=200)
    location: str = Field("", max_length=500, description="file:line (relative to the app) or a URL.")
    rule_id: str = Field("", max_length=100)
    fix: str = Field("", max_length=1000, description="Plain text: what to do about it.")
    reference_url: Optional[str] = Field(None, max_length=500, description="https only; anything else is dropped.")


class SeveritySummary(BaseModel):
    critical: int = Field(0, ge=0)
    high: int = Field(0, ge=0)
    medium: int = Field(0, ge=0)
    low: int = Field(0, ge=0)
    info: int = Field(0, ge=0)


class ScanResultReport(BaseModel):
    summary: SeveritySummary = Field(default_factory=SeveritySummary,
                                     description="Counts over everything found, including any beyond the findings sent.")
    findings: list[Finding] = Field(default_factory=list, description="At most 500; more is a 413.")
    truncated: bool = False
    scanner_version: str = Field("", max_length=100)
    message: str = Field("", max_length=1000, description="Plain text note shown with the result, e.g. "
                                                          "'No lockfiles found, so package checks were skipped.' "
                                                          "Say what was checked, so a clean result can't read "
                                                          "as 'all clear'.")
    output: Optional[str] = Field(None, max_length=1024 * 1024, description=OUTPUT_DESCRIPTION)


class ScanRun(BaseModel):
    id: str
    status: str
    message: str
    finished: bool


# ---- data access (shared DB only) -------------------------------------------

def _get_user(user_id: str, conn) -> Optional[dict]:
    row = conn.execute(
        "SELECT id, username, email, created_at FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if row is None:
        return None
    return {"user_id": row[0], "username": row[1], "email": row[2], "created_at": row[3]}


def _user_detail(user_id: str) -> Optional[dict]:
    with shared_db.connection() as conn:
        user = _get_user(user_id, conn)
        if user is None:
            return None
        return {**user, "holds": holds.get_holds(user_id, conn=conn)}


def _place(user_id: str, hold: str, owner: str, message: str) -> Optional[bool]:
    with shared_db.connection() as conn:
        if _get_user(user_id, conn) is None:
            return None
        existed = any(h["name"] == hold for h in holds.get_holds(user_id, conn=conn))
        holds.place_hold(user_id, hold, owner, message, conn=conn)
        return not existed


def _lift(user_id: str, hold: str) -> Optional[bool]:
    with shared_db.connection() as conn:
        if _get_user(user_id, conn) is None:
            return None
        return holds.lift_hold(user_id, hold, conn=conn, lifted_by="plugin")


def _new_link(user_id: str, hold: str, ttl_hours: int) -> Optional[str]:
    """Mint a fresh link if the user currently has the hold. None otherwise."""
    with shared_db.connection() as conn:
        if not any(h["name"] == hold for h in holds.get_holds(user_id, conn=conn)):
            return None
        return mint(user_id, hold, ttl_hours, conn, issued_by="plugin")


# ---- routes -----------------------------------------------------------------

def build_router(limiter) -> APIRouter:
    """The /api/plugin/v1 router. main.py passes its slowapi limiter (no import cycle)."""
    router = APIRouter(prefix=PREFIX, tags=["plugin service API"])
    limit = limiter.limit(RATE_LIMIT, key_func=plugin_rate_limit_key)

    @router.get("/holds/{hold}/users", response_model=HeldUsersPage)
    @limit
    async def list_held_users(
        request: Request, hold: str,
        limit_: int = Query(50, alias="limit", ge=1, le=holds.MAX_LIST_LIMIT),
        cursor: Optional[str] = None,
        plugin: registry.Plugin = Depends(ensure_plugin_client),
    ):
        _require_owned(plugin, hold)
        try:
            users, next_cursor = await run_in_threadpool(holds.users_with_hold, hold, limit_, cursor)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid_cursor",
                                headers={CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION})
        return HeldUsersPage(users=users, next_cursor=next_cursor)

    @router.get("/users/{user_id}", response_model=PluginUserDetail)
    @limit
    async def get_user(request: Request, user_id: str,
                       plugin: registry.Plugin = Depends(ensure_plugin_client)):
        detail = await run_in_threadpool(_user_detail, user_id)
        if detail is None:
            raise _not_found("user_not_found")
        return detail

    @router.put("/users/{user_id}/holds/{hold}", response_model=HoldChange)
    @limit
    async def place_hold(request: Request, user_id: str, hold: str, body: PlaceHoldRequest,
                         plugin: registry.Plugin = Depends(ensure_plugin_client)):
        _require_owned(plugin, hold)
        changed = await run_in_threadpool(_place, user_id, hold, plugin.name, body.message)
        if changed is None:
            raise _not_found("user_not_found")
        return HoldChange(user_id=user_id, hold=hold, changed=changed)

    @router.delete("/users/{user_id}/holds/{hold}", response_model=HoldChange)
    @limit
    async def lift_hold(request: Request, user_id: str, hold: str,
                        plugin: registry.Plugin = Depends(ensure_plugin_client)):
        _require_owned(plugin, hold)
        changed = await run_in_threadpool(_lift, user_id, hold)
        if changed is None:
            raise _not_found("user_not_found")
        return HoldChange(user_id=user_id, hold=hold, changed=changed)

    @router.delete("/users/{user_id}", response_model=AccountDeleted)
    @limit
    async def delete_user(request: Request, user_id: str,
                          plugin: registry.Plugin = Depends(ensure_plugin_client)):
        """Delete an account that holds one of this plugin's holds and never got in.

        Opt-in per plugin (may_delete_held_accounts). 409 with a reason when a guard
        refuses: not_permitted, no_owned_hold, has_logged_in or provisioned (accounts.py).
        """
        import accounts

        status = await run_in_threadpool(accounts.delete_never_admitted_account, user_id, plugin)
        if status == accounts.NOT_FOUND:
            raise _not_found("user_not_found")
        if status != accounts.OK:
            print(f"[PLUGINS] service api: {plugin.name} delete refused ({status})")
            raise HTTPException(status_code=409, detail=status,
                                headers={CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION})
        return AccountDeleted(user_id=user_id, deleted=True)

    @router.post("/users/{user_id}/holds/{hold}/redeem-links", response_model=RedeemLink)
    @limit
    async def new_redeem_link(request: Request, user_id: str, hold: str,
                              body: Optional[RedeemLinkRequest] = None,
                              plugin: registry.Plugin = Depends(ensure_plugin_client)):
        _require_owned(plugin, hold)
        ttl = (body or RedeemLinkRequest()).ttl_hours
        url = await run_in_threadpool(_new_link, user_id, hold, ttl)
        if url is None:
            # Covers an unknown user too: either way there is no such hold to resend.
            raise _not_found("hold_not_present")
        return RedeemLink(user_id=user_id, hold=hold, url=url, ttl_hours=ttl)

    # ---- app scanners (CORE-57, CORE-58) -------------------------------------

    def _require_scanner(plugin: registry.Plugin) -> None:
        if not plugin.app_scanner:
            print(f"[PLUGINS] service api: {plugin.name} refused: not an app_scanner plugin")
            raise HTTPException(status_code=403, detail="not_an_app_scanner",
                                headers={CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION})

    def _conflict(detail: str) -> HTTPException:
        return HTTPException(status_code=409, detail=detail, headers={CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION})

    def _run_answer(run: dict) -> ScanRun:
        return ScanRun(id=run["id"], status=run["status"], message=run["message"], finished=run["finished"])

    @router.get("/app-scanner/schedules", response_model=SchedulesPage)
    @limit
    async def list_scanner_schedules(
        request: Request,
        limit_: int = Query(200, alias="limit", ge=1, le=500),
        cursor: Optional[str] = None,
        plugin: registry.Plugin = Depends(ensure_plugin_client),
    ):
        """Every schedule that isn't Off for this plugin's scanners, to rebuild timers."""
        _require_scanner(plugin)
        try:
            return await run_in_threadpool(app_scanner.list_schedules, plugin, limit_, cursor)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="invalid_cursor",
                                headers={CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION})

    @router.post("/users/{user_id}/apps/{app_id}/scanners/{scanner}/scans", response_model=ScheduledRun)
    @limit
    async def create_scheduled_run(request: Request, user_id: str, app_id: str, scanner: str,
                                   body: Optional[ScheduledRunRequest] = None,
                                   plugin: registry.Plugin = Depends(ensure_plugin_client)):
        """A run for a schedule that's due, with the app's current target. 404
        not_scheduled when that scanner is off or unscheduled for the app: drop the timer."""
        _require_scanner(plugin)
        run = await run_in_threadpool(app_scanner.scheduled_run, plugin, user_id, app_id, scanner)
        if run is None:
            raise _not_found("not_scheduled")
        return run

    @router.put("/scans/{run_id}/status", response_model=ScanRun)
    @limit
    async def report_scan_status(request: Request, run_id: str, body: ScanStatusReport,
                                 plugin: registry.Plugin = Depends(ensure_plugin_client)):
        """Move a run forward. 404 if the run isn't this plugin's; 409 finished once it's done."""
        _require_scanner(plugin)
        from domains.app_health import scans
        try:
            run = await run_in_threadpool(app_scanner.report_status, plugin, run_id, body.status, body.message,
                                          body.step, body.progress, body.output)
        except scans.RunFinished:
            raise _conflict("finished")
        except scans.InvalidTransition:
            raise _conflict("invalid_status")
        if run is None:
            raise _not_found("run_not_found")
        return _run_answer(run)

    @router.put("/scans/{run_id}/result", response_model=ScanRun)
    @limit
    async def report_scan_result(request: Request, run_id: str, body: ScanResultReport,
                                 plugin: registry.Plugin = Depends(ensure_plugin_client)):
        """Finish a run as succeeded with its findings. 413 over 500 findings; 409 once finished."""
        _require_scanner(plugin)
        from domains.app_health import scans
        if len(body.findings) > scans.MAX_FINDINGS:
            raise HTTPException(status_code=413, detail="too_many_findings",
                                headers={CONTRACT_HEADER: PLUGIN_CONTRACT_VERSION})
        findings = app_scanner.parse_findings(body.findings)
        try:
            run = await run_in_threadpool(app_scanner.report_result, plugin, run_id,
                                          body.summary.model_dump(), findings, body.truncated,
                                          body.scanner_version, body.message, body.output)
        except scans.RunFinished:
            raise _conflict("finished")
        if run is None:
            raise _not_found("run_not_found")
        return _run_answer(run)

    return router
