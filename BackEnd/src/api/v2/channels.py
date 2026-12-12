"""D6 channels over HTTP, the part moved in step 6: a channel's editor templates as
JSON (04a §5, TMPL-API-001). Replaces GET /api/get-prompt-templates/{channel}, which
answered with a JSON string. Channel and template CRUD stay at /api/channels and
/api/prompts for now (04a §9, step 6).
"""
from fastapi import APIRouter, Depends, HTTPException


def build_router(*, ensure_user_context) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["channels"])

    @router.get("/channels/{channel}/templates")
    def channel_templates(channel: str, user_id: str = Depends(ensure_user_context)):
        """The templates for a channel, by its id or name: [{id, name, template, tags}]."""
        from channels import find_channel
        from prompt import templates_for_channel
        found = find_channel(channel)
        if found is None:
            raise HTTPException(status_code=404, detail={"code": "channel_not_found",
                                                         "message": "No channel with that id or name."})
        return templates_for_channel(found["id"])

    return router
