"""What other code may use from D5 voice (04a §3)."""
from domains.voice.model import MAX_NAME, MAX_PROMPT, compose_system_prompt  # noqa: F401
from domains.voice.service import (  # noqa: F401
    analyse,
    create_voice,
    delete_voice,
    get_or_none,
    get_voice,
    list_voices,
    prompt_for,
    update_voice,
)
