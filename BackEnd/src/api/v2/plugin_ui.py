"""Plugin UI actions under /api/v2/plugin-ui (CORE-20, CORE-21; moved in step 9).

- GET  /api/v2/plugin-ui/actions                       the buttons plugins declared, for Web
                                                       to draw. Empty when plugins are off
- POST /api/v2/plugin-ui/actions/{plugin}/{action_id}  {screen, values}: queue what the user
                                                       entered for the declaring plugin
"""
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from plugins import registry as plugin_registry
from plugins import ui_actions as plugin_ui_actions
from plugins import ui_submissions as plugin_ui_submissions

UI_ACTION_RATE_LIMIT = "10/hour"
UI_ACTION_LIMITED = "You've sent several of these recently. Please try again later."


class UiActionSubmission(BaseModel):
    screen: Optional[str] = None
    values: dict[str, Any] = {}


def build_router(*, limiter, ensure_user_context, user_key) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["plugin-ui"])

    def action_key(request: Request) -> str:
        """Per user *and* per action, so one plugin's button can't use up another's allowance."""
        params = request.path_params
        return f"{user_key(request)}:action:{params.get('plugin')}/{params.get('action_id')}"

    @router.get("/plugin-ui/actions")
    async def get_actions(user_id: str = Depends(ensure_user_context)):
        actions = await run_in_threadpool(plugin_registry.get_ui_actions)
        return {"actions": [action.public() for action in actions]}

    @router.post("/plugin-ui/actions/{plugin}/{action_id}")
    @limiter.limit(UI_ACTION_RATE_LIMIT, key_func=action_key, error_message=UI_ACTION_LIMITED)
    async def submit_action(request: Request, plugin: str, action_id: str, body: UiActionSubmission,
                            user_id: str = Depends(ensure_user_context)):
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

    return router
