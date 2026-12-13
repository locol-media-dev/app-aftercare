"""D2 campaigns over HTTP: /api/v2/projects, their ideas, stars, snippets and the
working list (04a §5).

Replaces the original's project and idea routes (E-006 … E-008, E-010 … E-020) with no
compatibility shims, among them the two replace-the-whole-list saves (E-007 projects,
E-012 ideas). Everything is decided in domains/campaigns/service.py; this module only
maps HTTP to it.

Idea-list writes need If-Match with the list version from GET .../ideas (or the
version a previous write returned): none is 428, a stale one 412 with the current
version. Each write returns the new version in an ETag header and in the body. The
project and idea lists page with ?limit=&cursor= (api/v2/common.py).
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from api.v2.common import Page, require_if_match
from domains.campaigns import public as campaigns


class ProjectCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=500)
    question_set: str = Field(..., max_length=200)
    story_idea_id: Optional[str] = Field(None, max_length=100)


class ProjectPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=500)
    voice_id: Optional[str] = Field(None, max_length=100)


class SurveyBody(BaseModel):
    """The project survey's answers, as Web's form holds them ({key: {value, ...}}). The
    question set is the one fixed at creation, so it isn't sent (BR-CAMP-02)."""
    model_config = ConfigDict(extra="forbid")
    survey_data: dict
    survey_type: str = Field("project_survey", max_length=100)


class IdeaFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Optional[str] = Field(None, max_length=2000)
    description: Optional[str] = Field(None, max_length=20_000)
    content_type: Optional[str] = Field(None, max_length=1000)
    goal: Optional[str] = Field(None, max_length=5000)
    # A channel by id or by name; one of the project's channels (BR-IDEA-02).
    channel_id: Optional[str] = Field(None, max_length=200)
    platform: Optional[str] = Field(None, max_length=200)


class IdeaCreateBody(IdeaFields):
    title: str = Field(..., max_length=2000)
    id: Optional[str] = Field(None, max_length=100)
    position: Optional[int] = Field(None, ge=1)


class GenerateIdeasBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_replace: bool = False


class StarBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    starred: bool


class SnippetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(..., min_length=1, max_length=5000)


def _etag(response: Response, result: dict) -> dict:
    if result.get("version") is not None:
        response.headers["ETag"] = f'"{result["version"]}"'
    return result


def build_router(*, limiter, ensure_user_context, user_key, llm_limit: str) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["campaigns"])

    # ---- projects ----------------------------------------------------------------------
    @router.get("/projects")
    def list_projects(archived: Optional[bool] = False, page: Page = Depends(),
                      user_id: str = Depends(ensure_user_context)):
        """The user's projects in creation order. ?archived=true for archived ones only."""
        return page.apply(campaigns.list_projects(archived))

    @router.post("/projects", status_code=201)
    def create_project(body: ProjectCreateBody, user_id: str = Depends(ensure_user_context)):
        """Add one project (never rewrites the list). Pre-fills Generated Story from a story idea."""
        return campaigns.create_project(body.name, body.question_set, body.story_idea_id)

    @router.get("/projects/{project_id}")
    def get_project(project_id: str, user_id: str = Depends(ensure_user_context)):
        return campaigns.get_project(project_id)

    @router.patch("/projects/{project_id}")
    def patch_project(project_id: str, body: ProjectPatchBody, user_id: str = Depends(ensure_user_context)):
        """Rename, and/or set the voice (null voice_id goes back to the house style)."""
        sent = body.model_fields_set
        return campaigns.update_project(project_id, name=body.name, voice_id=body.voice_id,
                                        set_voice="voice_id" in sent)

    @router.patch("/projects/{project_id}/survey")
    def save_survey(project_id: str, body: SurveyBody, user_id: str = Depends(ensure_user_context)):
        """Save the project survey's answers (replacing them). 404 for an unknown project.
        Moved from POST /api/save-project in step 9."""
        from fastapi import HTTPException
        result = campaigns.save_survey(project_id, body.survey_type, body.survey_data)
        if not result.get("success"):
            raise HTTPException(status_code=500, detail={"code": "survey_not_saved",
                                                         "message": "Couldn't save the survey. Try again."})
        return {"project_id": project_id, "saved": True}

    @router.post("/projects/{project_id}:archive")
    def archive_project(project_id: str, user_id: str = Depends(ensure_user_context)):
        return campaigns.archive_project(project_id, True)

    @router.post("/projects/{project_id}:restore")
    def restore_project(project_id: str, user_id: str = Depends(ensure_user_context)):
        return campaigns.archive_project(project_id, False)

    @router.delete("/projects/{project_id}", status_code=204)
    def delete_project(project_id: str, user_id: str = Depends(ensure_user_context)):
        """Delete the project with its survey, ideas, stars, snippets and drafts."""
        campaigns.delete_project(project_id)
        return Response(status_code=204)

    # ---- ideas ---------------------------------------------------------------------------
    @router.get("/projects/{project_id}/ideas")
    def list_ideas(project_id: str, response: Response, page: Page = Depends(),
                   user_id: str = Depends(ensure_user_context)):
        """{items, version, next_cursor}: ideas in order, each with starred and its current draft."""
        return _etag(response, page.apply(campaigns.list_ideas(project_id)))

    @router.post("/projects/{project_id}/ideas:generate")
    @limiter.limit(llm_limit, key_func=user_key)
    async def generate_ideas(request: Request, project_id: str, body: GenerateIdeasBody,
                             response: Response, user_id: str = Depends(ensure_user_context)):
        """Generate the series from the saved surveys. Replaces existing ideas only with
        confirm_replace (409 confirm_required otherwise). One model call."""
        return _etag(response, await campaigns.generate_ideas(project_id, body.confirm_replace))

    @router.post("/projects/{project_id}/ideas", status_code=201)
    def add_idea(project_id: str, body: IdeaCreateBody, response: Response,
                 user_id: str = Depends(ensure_user_context),
                 if_match: str = Depends(require_if_match)):
        fields = body.model_dump(exclude={"id", "position"})
        return _etag(response, campaigns.add_idea(project_id, fields, body.position, body.id, if_match))

    @router.patch("/projects/{project_id}/ideas/{idea_id}")
    def update_idea(project_id: str, idea_id: str, body: IdeaFields, response: Response,
                    user_id: str = Depends(ensure_user_context),
                    if_match: str = Depends(require_if_match)):
        fields = body.model_dump(exclude_unset=True)
        return _etag(response, campaigns.update_idea(project_id, idea_id, fields, if_match))

    @router.delete("/projects/{project_id}/ideas/{idea_id}")
    def delete_idea(project_id: str, idea_id: str, response: Response,
                    user_id: str = Depends(ensure_user_context),
                    if_match: str = Depends(require_if_match)):
        """Delete one idea with its star and snippets. Its drafts stay in history."""
        return _etag(response, campaigns.delete_idea(project_id, idea_id, if_match))

    @router.put("/projects/{project_id}/ideas/{idea_id}/star")
    def star_idea(project_id: str, idea_id: str, body: StarBody,
                  user_id: str = Depends(ensure_user_context)):
        return campaigns.set_star(project_id, idea_id, body.starred)

    @router.get("/working-list")
    def working_list(recent: Optional[int] = Query(None, ge=1, le=campaigns.MAX_RECENT_LIMIT),
                     user_id: str = Depends(ensure_user_context)):
        """The Hot List: starred ideas, then recently drafted ones. recent is 1-20."""
        return campaigns.working_list(recent)

    # ---- snippets -------------------------------------------------------------------------
    @router.post("/projects/{project_id}/ideas/{idea_id}/snippets", status_code=201)
    @limiter.limit(llm_limit, key_func=user_key)
    async def brainstorm(request: Request, project_id: str, idea_id: str, body: SnippetBody,
                         user_id: str = Depends(ensure_user_context)):
        """Ask the AI about the stored idea; the reply is saved as a snippet."""
        return await campaigns.brainstorm(project_id, idea_id, body.prompt)

    @router.get("/projects/{project_id}/ideas/{idea_id}/snippets")
    def list_snippets(project_id: str, idea_id: str, user_id: str = Depends(ensure_user_context)):
        return campaigns.snippets(project_id, idea_id)

    return router
