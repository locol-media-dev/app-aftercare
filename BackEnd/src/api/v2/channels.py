"""D6 channels and templates over HTTP: /api/v2/channels and /api/v2/templates (04a §5).

Replaces /api/channels, /api/prompts and /api/get-channels/ (E-034 … E-042) with no
compatibility shims. The table behind templates is still called `prompts`; the API
uses the domain word. Everything is decided in domains/channels; this module only maps
HTTP to it.

DELETE /channels/{id} answers 409 `in_use` while post ideas use the channel, unless
?reassign_to= names another channel to move them to (CHAN-API-001).
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from domains.channels import public as channels


class ChannelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Optional[str] = Field(None, max_length=100)
    name: str = Field(..., max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    content_types: Optional[List[str]] = Field(None, max_length=50)
    guidance: Optional[str] = Field(None, max_length=20_000)
    max_length: Optional[int] = None
    enabled: Optional[bool] = True
    tags: Optional[List[str]] = Field(None, max_length=50)


class ChannelPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    content_types: Optional[List[str]] = Field(None, max_length=50)
    guidance: Optional[str] = Field(None, max_length=20_000)
    max_length: Optional[int] = None
    enabled: Optional[bool] = None
    tags: Optional[List[str]] = Field(None, max_length=50)


class TemplateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Optional[str] = Field(None, max_length=100)
    name: str = Field(..., max_length=200)
    template: str = Field(..., max_length=50_000)
    tags: Optional[List[str]] = Field(None, max_length=50)


class TemplatePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=200)
    template: Optional[str] = Field(None, max_length=50_000)
    tags: Optional[List[str]] = Field(None, max_length=50)


def build_router(*, ensure_user_context) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["channels"])

    # ---- channels -------------------------------------------------------------------------
    @router.get("/channels")
    def list_channels(enabled: Optional[bool] = None, user_id: str = Depends(ensure_user_context)):
        """{items}: the user's channels by name. ?enabled=true for the ones new ideas may use."""
        return {"items": channels.list_channels(enabled_only=bool(enabled))}

    @router.post("/channels", status_code=201)
    def create_channel(body: ChannelBody, user_id: str = Depends(ensure_user_context)):
        return channels.create_channel(body.model_dump())

    @router.get("/channels/{channel_id}")
    def get_channel(channel_id: str, user_id: str = Depends(ensure_user_context)):
        return channels.get_channel(channel_id)

    @router.patch("/channels/{channel_id}")
    def update_channel(channel_id: str, body: ChannelPatch, user_id: str = Depends(ensure_user_context)):
        return channels.update_channel(channel_id, body.model_dump(exclude_unset=True))

    @router.delete("/channels/{channel_id}", status_code=204)
    def delete_channel(channel_id: str, reassign_to: Optional[str] = Query(None, max_length=100),
                       user_id: str = Depends(ensure_user_context)):
        """409 `in_use` while ideas use it, unless ?reassign_to= moves them first."""
        channels.delete_channel(channel_id, reassign_to)
        return Response(status_code=204)

    @router.get("/channels/{channel}/templates")
    def channel_templates(channel: str, user_id: str = Depends(ensure_user_context)):
        """The editor's templates for a channel, by its id or name: [{id, name, template, tags}]."""
        return channels.templates_for_channel(channel)

    # ---- templates ------------------------------------------------------------------------
    @router.get("/templates")
    def list_templates(user_id: str = Depends(ensure_user_context)):
        return {"items": channels.list_templates()}

    @router.post("/templates", status_code=201)
    def create_template(body: TemplateBody, user_id: str = Depends(ensure_user_context)):
        return channels.create_template(body.model_dump())

    @router.get("/templates/{template_id}")
    def get_template(template_id: str, user_id: str = Depends(ensure_user_context)):
        return channels.get_template(template_id)

    @router.patch("/templates/{template_id}")
    def update_template(template_id: str, body: TemplatePatch, user_id: str = Depends(ensure_user_context)):
        return channels.update_template(template_id, body.model_dump(exclude_unset=True))

    @router.delete("/templates/{template_id}", status_code=204)
    def delete_template(template_id: str, user_id: str = Depends(ensure_user_context)):
        channels.delete_template(template_id)
        return Response(status_code=204)

    return router
