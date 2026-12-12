"""D4 app_health over HTTP: /api/v2/apps and everything under it (04a §5, step 7).

Replaces /api/apps…, /api/app-scanners, /api/app-folders and /api/runs/{id}… with no
compatibility shims. Response bodies are as they were ("as today", 04a §5); what
changed is the paths: a run is reached through its app,

    /api/v2/apps/{app_id}/runs/{run_id}[/output | /explain | /findings/{fp}/explain]

and answers 404 when it isn't that app's run. Everything is decided in
domains/app_health (public.py); this module only maps HTTP to it (L-13).

Apps exist for the scanners app_scanner plugins offer, so every route but the list
answers 404 when no such plugin is declared, and the list says available: false.
That keeps a plain install exactly as it was: Web registers no page (CORE-61).
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from domains.app_health import public as app_health

SCAN_RUN_RATE_LIMIT = "20/hour"
FOLDER_RATE_LIMIT = "60/minute"


class AppAnswers(BaseModel):
    answers: dict


class ScannerSettingsUpdate(BaseModel):
    scanners: list[dict] = Field(..., max_length=50)


class ScannerChange(BaseModel):
    enabled: Optional[bool] = None
    options: Optional[dict] = None
    schedule: Optional[dict] = None
    run_now: bool = False


class ExplainRunRequest(BaseModel):
    again: bool = False


def _require_app_scanners():
    if not app_health.available():
        raise HTTPException(status_code=404, detail="Not Found")


def build_router(*, limiter, ensure_user_context, user_key, llm_limit: str) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["app_health"])

    # ---- apps ---------------------------------------------------------------------

    @router.get("/apps")
    async def list_apps(user_id: str = Depends(ensure_user_context)):
        """The user's apps with their last scan, and whether My Apps is available at all."""
        if not app_health.available():
            return {"available": False, "apps": []}
        return {"available": True, "apps": await run_in_threadpool(app_health.list_apps)}

    @router.post("/apps")
    async def create_app(body: AppAnswers, user_id: str = Depends(ensure_user_context)):
        _require_app_scanners()
        return await run_in_threadpool(app_health.create_app, body.answers)

    @router.get("/questionnaires/app")
    async def app_questionnaire(user_id: str = Depends(ensure_user_context)):
        """The App survey's questions (was /api/apps/survey-questions)."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.survey_questions)

    @router.get("/app-folders")
    @limiter.limit(FOLDER_RATE_LIMIT, key_func=user_key)
    async def browse_folders(request: Request, path: Optional[str] = None,
                             user_id: str = Depends(ensure_user_context)):
        """📁 Browse… for the App survey's folder path (CORE-70). Limited per user: each
        click is a plugin call."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.browse_folders, user_id, path)

    @router.get("/scanners")
    async def scanners(user_id: str = Depends(ensure_user_context)):
        """Every scanner the app_scanner plugins offer this user (CORE-57). Names none itself."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.catalogue, user_id)

    @router.get("/apps/{app_id}")
    async def get_app(app_id: str, user_id: str = Depends(ensure_user_context)):
        _require_app_scanners()
        return await run_in_threadpool(app_health.get_app, app_id)

    @router.put("/apps/{app_id}")
    async def update_app(app_id: str, body: AppAnswers, user_id: str = Depends(ensure_user_context)):
        _require_app_scanners()
        return await run_in_threadpool(app_health.update_app, app_id, body.answers)

    @router.delete("/apps/{app_id}")
    async def delete_app(app_id: str, user_id: str = Depends(ensure_user_context)):
        _require_app_scanners()
        return await run_in_threadpool(app_health.delete_app, app_id, user_id)

    # ---- the app's scanners and its page (CORE-58, CORE-64) ----------------------------

    @router.get("/apps/{app_id}/board")
    async def board(app_id: str, user_id: str = Depends(ensure_user_context)):
        """The app page in one call: the summary card, the overall line, one plain-words row
        per turned-on scanner, and the checks that could be turned on. A pure read."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.board, user_id, app_id)

    @router.get("/apps/{app_id}/scanners")
    async def scanner_settings(app_id: str, user_id: str = Depends(ensure_user_context)):
        _require_app_scanners()
        return await run_in_threadpool(app_health.scanner_settings, user_id, app_id)

    @router.put("/apps/{app_id}/scanners")
    async def save_settings(app_id: str, body: ScannerSettingsUpdate, user_id: str = Depends(ensure_user_context)):
        """Save the Scanners tab, then start a run for each scanner with Run now ticked."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.save_settings, user_id, app_id, body.scanners)

    @router.put("/apps/{app_id}/scanners/{plugin_name}/{scanner}")
    async def save_one(app_id: str, plugin_name: str, scanner: str, body: ScannerChange,
                       user_id: str = Depends(ensure_user_context)):
        """One scanner's settings: 🗓 sends a schedule, ⚙️ options or enabled. Same checks and
        plugin events as the bulk save."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.save_one, user_id, app_id,
                                       app_health.scanner_id(plugin_name, scanner),
                                       body.model_dump(exclude_none=True))

    @router.post("/apps/{app_id}/scanners/{plugin_name}/{scanner}/run")
    @limiter.limit(SCAN_RUN_RATE_LIMIT, key_func=user_key)
    async def start_run(request: Request, app_id: str, plugin_name: str, scanner: str,
                        user_id: str = Depends(ensure_user_context)):
        """▶ Run now (CORE-58). The scan itself is asynchronous: this returns the queued run."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.start_run, user_id, app_id,
                                       app_health.scanner_id(plugin_name, scanner))

    @router.post("/apps/{app_id}/recommended")
    @limiter.limit(SCAN_RUN_RATE_LIMIT, key_func=user_key)
    async def turn_on_recommended(request: Request, app_id: str, user_id: str = Depends(ensure_user_context)):
        """✨ Turn on the recommended checks, with their defaults, started now."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.turn_on_recommended, user_id, app_id)

    @router.post("/apps/{app_id}/run-all")
    @limiter.limit(SCAN_RUN_RATE_LIMIT, key_func=user_key)
    async def run_all(request: Request, app_id: str, user_id: str = Depends(ensure_user_context)):
        """▶ Run all: every turned-on scanner that's ready and not already running."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.run_all, user_id, app_id)

    @router.get("/apps/{app_id}/results")
    async def results(app_id: str, user_id: str = Depends(ensure_user_context)):
        """Per scanner: the last run and the last successful run's findings (🆕 marked)."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.results, app_id)

    # ---- runs, nested under their app ------------------------------------------------

    @router.get("/apps/{app_id}/runs")
    async def list_runs(app_id: str, scanner: Optional[str] = Query(None, max_length=110),
                        user_id: str = Depends(ensure_user_context)):
        _require_app_scanners()
        return await run_in_threadpool(app_health.list_runs, app_id, scanner)

    @router.get("/apps/{app_id}/runs/{run_id}")
    async def get_run(app_id: str, run_id: str, user_id: str = Depends(ensure_user_context)):
        """One run with its findings, timeline, saved reading and `plain_summary` ("What
        happened" without an AI model, CORE-63)."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.get_run, user_id, app_id, run_id)

    @router.get("/apps/{app_id}/runs/{run_id}/output")
    async def run_output(app_id: str, run_id: str, user_id: str = Depends(ensure_user_context)):
        """The scanner's own output for a run (CORE-62): cleaned, masked plain text."""
        _require_app_scanners()
        return await run_in_threadpool(app_health.run_output, app_id, run_id)

    @router.post("/apps/{app_id}/runs/{run_id}/explain")
    @limiter.limit(llm_limit, key_func=user_key)
    async def explain_run(request: Request, app_id: str, run_id: str, body: Optional[ExplainRunRequest] = None,
                          user_id: str = Depends(ensure_user_context)):
        """What happened (CORE-63): the saved plain-words reading of a finished run, or a new
        one from the user's own AI model (saved). 409 no_llm / not_finished; 502 llm_failed."""
        _require_app_scanners()
        await run_in_threadpool(app_health.require_run, app_id, run_id)
        return await app_health.explain_run(user_id, run_id, again=bool(body and body.again))

    @router.post("/apps/{app_id}/runs/{run_id}/findings/{fingerprint}/explain")
    @limiter.limit(llm_limit, key_func=user_key)
    async def explain_finding(request: Request, app_id: str, run_id: str, fingerprint: str,
                              user_id: str = Depends(ensure_user_context)):
        """💡 Explain this (CORE-60): one finding in plain words, with a prompt for the user's
        builder. Not stored."""
        _require_app_scanners()
        await run_in_threadpool(app_health.require_run, app_id, run_id)
        return await app_health.explain_finding(user_id, run_id, fingerprint)

    return router
