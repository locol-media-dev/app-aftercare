"""POST /api/v2/defaults:restore (step 6, D6/D7; 04a §5, retires E-051).

Adds the seed channels, LLM rows and drafting templates the user doesn't have, by id,
and changes nothing else: no row is updated or deleted (BR-TMPL-01). The original's
restore was GET /api/load-buttons/{kind}, which rewrote every seed row - LLM keys
included - and deleted rows missing from the seed (L-09, API-GAP-18).
"""
from typing import List, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

Kind = Literal["channels", "llms", "templates"]


class RestoreBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kinds: List[Kind] = Field(default_factory=lambda: ["channels", "llms", "templates"],
                              min_length=1, max_length=3)


def restore_missing(kinds) -> dict:
    """{kind: rows added} for each kind asked for."""
    added = {}
    for kind in dict.fromkeys(kinds):
        if kind == "channels":
            from load_channels import sync_channel_table
            added[kind] = sync_channel_table("", only_missing=True)
        elif kind == "llms":
            from load_llms import sync_table
            added[kind] = sync_table("", "llms", only_missing=True)
        else:
            from load_prompts import sync_prompts_table
            added[kind] = sync_prompts_table("", only_missing=True)
    return {"added": added}


def build_router(*, ensure_user_context) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["defaults"])

    @router.post("/defaults:restore")
    def restore(body: RestoreBody, user_id: str = Depends(ensure_user_context)):
        return restore_missing(body.kinds)

    return router
