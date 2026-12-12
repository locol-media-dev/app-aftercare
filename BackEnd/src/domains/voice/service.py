"""D5 voice (04a §2.4): create, read, update and delete saved voices, analyse writing
samples into a suggested voice prompt, and the prompt a voice contributes to drafting.

Unknown ids are 404 voice_not_found on read, update and delete (GEN-API-004). Which
voice a project writes in belongs to the project (D2, projects.voice_id). A project
whose voice was deleted reads as having none, because D2 resolves the id through
prompt_for/get_or_none here, so deleting a voice never needs to write D2's tables.
"""
from typing import List, Optional

from domains.voice import repository
from domains.voice.model import clean_fields, problem

NOT_FOUND = "No voice with that id."


def _dto(row: dict) -> dict:
    """The voice as the API shows it. `voice_prompt` is the name Web and MCP have always
    used; `prompt` is the same text under the 04a name."""
    return {"id": row["id"], "name": row["name"], "prompt": row["voice_prompt"],
            "voice_prompt": row["voice_prompt"], "created_at": row["created_at"],
            "updated_at": row["updated_at"]}


def list_voices() -> List[dict]:
    return [_dto(r) for r in repository.list_voices()]


def get_or_none(voice_id: Optional[str]) -> Optional[dict]:
    if not voice_id:
        return None
    row = repository.get_voice(voice_id)
    return _dto(row) if row else None


def get_voice(voice_id: str) -> dict:
    voice = get_or_none(voice_id)
    if voice is None:
        raise problem(404, "voice_not_found", NOT_FOUND)
    return voice


def create_voice(name: str, prompt: str) -> dict:
    fields = clean_fields(name, prompt, require=True)
    return _dto(repository.insert_voice(fields["name"], fields["prompt"]))


def update_voice(voice_id: str, name: Optional[str] = None, prompt: Optional[str] = None) -> dict:
    get_voice(voice_id)
    fields = clean_fields(name, prompt, require=False)
    repository.update_voice(voice_id, fields.get("name"), fields.get("prompt"))
    return get_voice(voice_id)


def delete_voice(voice_id: str) -> None:
    if not repository.delete_voice(voice_id):
        raise problem(404, "voice_not_found", NOT_FOUND)


def prompt_for(voice_id: Optional[str]) -> Optional[str]:
    """The voice's prompt, or None for no voice or one that no longer exists: a deleted
    voice degrades to the house style rather than failing a generation."""
    voice = get_or_none(voice_id)
    return voice["prompt"] if voice else None


async def analyse(samples: str) -> dict:
    """A suggested voice prompt from 300-20,000 characters of the user's own writing.
    One model call; the samples are never stored or logged. 422 invalid_samples."""
    from find_your_voice import FindYourVoiceRequest, find_your_voice_invoke, validate_samples
    message = validate_samples(samples)
    if message:
        raise problem(422, "invalid_samples", message)
    result = await find_your_voice_invoke(FindYourVoiceRequest(samples=samples))
    if result.get("error"):
        raise problem(422, "invalid_samples", result["error"])
    return {"suggested_prompt": result.get("voice_prompt", ""),
            "voice_prompt": result.get("voice_prompt", "")}
