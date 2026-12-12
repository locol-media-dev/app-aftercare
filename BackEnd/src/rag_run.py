"""The content-writing agent. Drafting itself (generate, revise, save) moved to
domains/drafting in step 3; this module only builds the request-scoped agent."""


from llm import LLM, DEFAULT_SYSTEM_PROMPT
from domains.voice.public import compose_system_prompt
import logging
import os

# Configure logging
logger = logging.getLogger(__name__)

# Debug mode flag
DEBUG = os.environ.get("DEBUG", "").lower() in ("true", "1", "yes")

def content_agent_create(llm_name="default", voice_prompt=None):
    """
    Build a content generation agent for the calling request.

    The result is request-scoped and deliberately not cached anywhere. This process
    serves every user from one interpreter, and LLM configurations - including API
    keys - live in per-user databases resolved through a ContextVar. An agent held
    past the end of a request would carry one user's key and model into the next
    user's generation.

    Args:
        llm_name: The LLM configuration ID to use (default: "default")
        voice_prompt: Saved writing-style prompt to write in, or None for the
            neutral house style

    Returns:
        A new LLM instance

    Raises:
        HTTPException: 404 if no LLM is configured under that id
        Exception: If LLM initialization fails
    """
    try:
        print(f"[RAG] Creating content agent with LLM: {llm_name}"
              f"{' (voice applied)' if voice_prompt else ''}")
        logger.info(f"Creating content agent with LLM: {llm_name}")
        # Default system prompt (digital marketing expert), with the selected voice
        # layered on top when the request carried one.
        if voice_prompt:
            agent = LLM(llm_name, compose_system_prompt(DEFAULT_SYSTEM_PROMPT, voice_prompt))
        else:
            agent = LLM(llm_name)
        print(f"[RAG] Content agent created successfully: {agent.llm_selected.get('name')}")
        logger.info(f"Content agent created successfully: {agent.llm_selected.get('name')}")
        return agent
    except Exception as e:
        print(f"[RAG] ERROR: Failed to create content agent with LLM {llm_name}: {str(e)}")
        logger.error(f"Failed to create content agent with LLM {llm_name}: {str(e)}", exc_info=DEBUG)
        raise
