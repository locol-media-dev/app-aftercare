"""D5 voice over HTTP: /api/v2/voices (04a §5).

Replaces /api/voices, /api/voices/{id}, /api/findYourVoice and the per-project voice
routes (E-029 … E-033) with no compatibility shims. A project's voice is set with
PATCH /api/v2/projects/{id} {voice_id} (D2). Everything is decided in
domains/voice/service.py; this module only maps HTTP to it.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from domains.voice import public as voice


class VoiceCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., max_length=1000)
    # `prompt` (04a) or `voice_prompt` (the name Web has always sent): one of them.
    prompt: Optional[str] = Field(None, max_length=50_000)
    voice_prompt: Optional[str] = Field(None, max_length=50_000)


class VoicePatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=1000)
    prompt: Optional[str] = Field(None, max_length=50_000)
    voice_prompt: Optional[str] = Field(None, max_length=50_000)


class AnalyseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Bounded generously above 20,000 so an oversized paste gets the friendly 422.
    samples: str = Field(..., max_length=100_000)


def build_router(*, limiter, ensure_user_context, user_key, llm_limit: str) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["voice"])

    @router.post("/voices:analyse")
    @limiter.limit(llm_limit, key_func=user_key)
    async def analyse(request: Request, body: AnalyseBody, user_id: str = Depends(ensure_user_context)):
        """A suggested voice prompt from pasted writing. Saves nothing. One model call."""
        return await voice.analyse(body.samples)

    @router.get("/voices")
    def list_voices(user_id: str = Depends(ensure_user_context)):
        return {"items": voice.list_voices()}

    @router.post("/voices", status_code=201)
    def create_voice(body: VoiceCreateBody, user_id: str = Depends(ensure_user_context)):
        return voice.create_voice(body.name, body.prompt if body.prompt is not None else body.voice_prompt)

    @router.get("/voices/{voice_id}")
    def get_voice(voice_id: str, user_id: str = Depends(ensure_user_context)):
        return voice.get_voice(voice_id)

    @router.patch("/voices/{voice_id}")
    def update_voice(voice_id: str, body: VoicePatchBody, user_id: str = Depends(ensure_user_context)):
        prompt = body.prompt if body.prompt is not None else body.voice_prompt
        return voice.update_voice(voice_id, body.name, prompt)

    @router.delete("/voices/{voice_id}", status_code=204)
    def delete_voice(voice_id: str, user_id: str = Depends(ensure_user_context)):
        voice.delete_voice(voice_id)
        return Response(status_code=204)

    return router
