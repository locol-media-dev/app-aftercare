"""D1 story discovery over HTTP: /api/v2/profile, /api/v2/questionnaires/business and
/api/v2/stories (04a §5).

Replaces the original's business-survey and story routes (E-001 … E-005) with no
compatibility shims: the whole-survey save, the story generation that took the survey
from the client, and the "open agent" check that retained nothing. Everything is
decided in domains/story_discovery/service.py; this module only maps HTTP to it.

PATCH /profile takes only the answers that change and If-Match with the version from
GET (428 without it, 412 when stale). Each read and write returns the version in an ETag.
"""
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from api.v2.common import require_if_match
from domains.story_discovery import public as story_discovery


class ProfilePatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # {question_id: value}; null clears an answer. Validated against the questionnaire.
    answers: Dict[str, Any] = Field(..., max_length=200)


class GenerateStoriesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_replace: bool = False


def _etag(response: Response, result: dict) -> dict:
    response.headers["ETag"] = f'"{result["version"]}"'
    return result


def build_router(*, limiter, ensure_user_context, user_key, llm_limit: str) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["story discovery"])

    @router.get("/profile")
    def get_profile(response: Response, user_id: str = Depends(ensure_user_context)):
        """The business profile: {answers, completeness, version, updated_at}."""
        return _etag(response, story_discovery.get_profile())

    @router.patch("/profile")
    def save_profile(body: ProfilePatchBody, response: Response,
                     user_id: str = Depends(ensure_user_context),
                     if_match: str = Depends(require_if_match)):
        """Save some answers. 428 without If-Match, 422 invalid_answers (nothing saved),
        412 version_mismatch."""
        return _etag(response, story_discovery.save_answers(body.answers, if_match))

    @router.get("/questionnaires/business")
    def business_questionnaire(user_id: str = Depends(ensure_user_context)):
        """The business questions, page by page, with the user's answers."""
        return story_discovery.questionnaire()

    @router.get("/stories")
    def list_stories(user_id: str = Depends(ensure_user_context)):
        """The current story set: {items, set_id, generated_at}."""
        return story_discovery.list_stories()

    @router.post("/stories:generate")
    @limiter.limit(llm_limit, key_func=user_key)
    async def generate_stories(request: Request, body: GenerateStoriesBody,
                               user_id: str = Depends(ensure_user_context)):
        """Generate a story set from the stored profile. 422 profile_incomplete; 409
        confirm_required when a set exists and confirm_replace isn't set. One model call."""
        return await story_discovery.generate_stories(body.confirm_replace)

    @router.get("/stories/{story_id}")
    def get_story(story_id: str, user_id: str = Depends(ensure_user_context)):
        return story_discovery.get_story(story_id)

    return router
