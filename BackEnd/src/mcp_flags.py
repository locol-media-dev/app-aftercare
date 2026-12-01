"""Feature flags and limits for the MCP interface (CORE-32 … CORE-43).

Read at call time, not import time, so tests can flip them with monkeypatch and a
config change takes effect on the next request rather than needing an import order.

AFTERCARE_MCP_ENABLED is read by both services: Web shows the Connect an AI assistant page,
BackEnd serves /api/mcp and the token routes. Unset means core behaves exactly as it
did before MCP existed.
"""

import os

DEFAULT_MAX_TOKENS_PER_USER = 10
DEFAULT_MAX_DRAFTS_PER_CALL = 3
DEFAULT_MCP_RATE_LIMIT = "120/minute"

_TRUTHY = ("1", "true", "yes", "on")


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY


def _positive_int(name: str, default: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default
    return default if value < 1 else min(value, maximum)


def mcp_enabled() -> bool:
    return _truthy("AFTERCARE_MCP_ENABLED")


def oauth_enabled() -> bool:
    """OAuth sign-in for remote clients (CORE-43). Only meaningful with MCP on."""
    return mcp_enabled() and _truthy("AFTERCARE_MCP_OAUTH_ENABLED")


def max_tokens_per_user() -> int:
    return _positive_int("AFTERCARE_MCP_MAX_TOKENS_PER_USER", DEFAULT_MAX_TOKENS_PER_USER, 100)


def max_drafts_per_call() -> int:
    return _positive_int("AFTERCARE_MCP_MAX_DRAFTS_PER_CALL", DEFAULT_MAX_DRAFTS_PER_CALL, 25)


def llm_rate_limit() -> str:
    """Same variable and default as main.LLM_RATE_LIMIT, so MCP and REST agree."""
    return os.environ.get("AFTERCARE_LLM_RATE_LIMIT", "20/minute")


def llm_batch_rate_limit() -> str:
    """Same variable and default as main.LLM_BATCH_RATE_LIMIT."""
    return os.environ.get("AFTERCARE_LLM_BATCH_RATE_LIMIT", "5/minute")


def mcp_rate_limit() -> str:
    return os.environ.get("AFTERCARE_MCP_RATE_LIMIT", "").strip() or DEFAULT_MCP_RATE_LIMIT
