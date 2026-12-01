"""Assistant tokens as the MCP SDK sees them (CORE-35).

The SDK's BearerAuthBackend calls verify_token() for every request to /api/mcp, answers
401 with WWW-Authenticate itself when it returns None, and makes the result available
to handlers through get_access_token() (a ContextVar its AuthContextMiddleware sets for
the request). That is the only thing this module does: turn our Principal into the
SDK's AccessToken, carrying the two ids the SDK has no field for.
"""

from typing import Optional

from fastapi.concurrency import run_in_threadpool
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier

import assistant_tokens
from assistant_tokens import Principal


class AftercareAccessToken(AccessToken):
    """The SDK's AccessToken plus who it is for. client_id holds the token id."""
    user_id: str
    source: str = "manual"


class AftercareTokenVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> Optional[AccessToken]:
        # A shared-database lookup: off the event loop, like every other DB call here.
        principal = await run_in_threadpool(assistant_tokens.resolve, token)
        if principal is None:
            return None
        return AftercareAccessToken(
            token="",  # never kept: nothing downstream needs the secret itself
            client_id=principal.token_id,
            scopes=sorted(principal.scopes),
            expires_at=int(principal.expires_at) if principal.expires_at else None,
            user_id=principal.user_id,
            source=principal.source,
        )


def current_principal() -> Optional[Principal]:
    """The principal for the MCP request being handled, or None outside one."""
    access = get_access_token()
    # Only our own token type, and only with a user: a call without one is refused rather
    # than run as "nobody" or some default user (CORE-45, CLAUDE.md §4.2).
    if not isinstance(access, AftercareAccessToken) or not access.user_id:
        return None
    return Principal(user_id=access.user_id, token_id=access.client_id,
                     scopes=frozenset(access.scopes), expires_at=access.expires_at,
                     source=access.source)
