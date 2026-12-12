"""D5 voice: the rules that need no database (04a §2.4).

A voice is a name (1-80 characters) and a prompt (1-5,000) describing how text should
sound. Before step 6 these limits were checked only by the MCP voice tools; here they
hold for every caller.
"""
from typing import Optional

from fastapi import HTTPException

MAX_NAME = 80
MAX_PROMPT = 5000


def problem(status: int, code: str, message: str, **extra) -> HTTPException:
    """An HTTPException that api_errors turns into problem+json with this code."""
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def clean_fields(name: Optional[str], prompt: Optional[str], require: bool) -> dict:
    """Trimmed name and prompt. 422 invalid_voice listing every problem."""
    problems, clean = [], {}
    if name is not None or require:
        value = (name or "").strip()
        if not 1 <= len(value) <= MAX_NAME:
            problems.append(f"Give the voice a name of 1 to {MAX_NAME} characters.")
        clean["name"] = value
    if prompt is not None or require:
        value = (prompt or "").strip()
        if not 1 <= len(value) <= MAX_PROMPT:
            problems.append(f"The voice prompt must be 1 to {MAX_PROMPT:,} characters.")
        clean["prompt"] = value
    if problems:
        raise problem(422, "invalid_voice", " ".join(problems), problems=problems)
    return clean


def compose_system_prompt(base_prompt: str, voice_prompt: str) -> str:
    """Layer a saved voice on top of an agent's own system prompt.

    The voice describes how the text should sound, nothing more. It is appended
    rather than substituted, and told explicitly not to override the task or the
    output format, because the base prompts here carry hard contracts the rest of
    the app depends on - the content agent's restricted-HTML instruction being the
    one that breaks visibly (quill_html_to_delta() renders whatever survives it).
    """
    if not voice_prompt or not voice_prompt.strip():
        return base_prompt
    return (
        f"{base_prompt}\n\n"
        "Write in the following voice. It describes how the text should sound - "
        "tone, rhythm, vocabulary, habits of punctuation. It does not change the "
        "task you were given, and it never overrides the required output format:\n\n"
        f"{voice_prompt.strip()}"
    )
