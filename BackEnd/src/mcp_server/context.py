"""@user_tool: the one decorator every MCP tool, prompt and resource handler wears (CORE-35).

It is the MCP form of `Depends(ensure_user_context)` (CLAUDE.md §4.1). For every call it:

1. reads the principal the SDK's bearer auth resolved (auth.current_principal);
2. checks the handler's scope (read / write / generate);
3. refuses a held account, as ensure_user_context does;
4. applies the per-token MCP limit and, for handlers that reach an LLM, the *same*
   per-user limit as the REST route they mirror - one budget for the UI and the
   assistant;
5. runs the handler as that user (db_manager.user_context) after the same idempotent
   seed repair REST requests get;
6. turns any failure into a generic, user-readable message with a reference id, and
   logs the detail. The SDK would otherwise put the exception text in the result
   ("Error executing tool x: <str(e)>"), which is exactly the CORE-10 leak;
7. logs one line per call: name, token id, user id, outcome, duration. Never arguments
   or results - they hold survey answers and drafts.

One connection, one user (CORE-45): the call is *pinned* to the token's user
(db_manager.user_context(..., pinned=True)), so nothing a handler reaches can switch to
another user's file, and the user is checked again after the handler returns. No
handler may take a parameter that could name a user (FORBIDDEN_PARAMS): the token is
the only thing that says whose data a call is about, and registration fails otherwise.

The ContextVar is set inside the call, not in HTTP middleware: the SDK runs handlers in
tasks of its own, and only the call itself is guaranteed to see what it sets.

REGISTRY is the catalogue. runtime.py registers everything in it with the server, and
tests/test_mcp_catalogue.py pins it against the CORE-33 table.
"""

import functools
import inspect
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from limits import parse as parse_limit
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

import db_manager
import holds
import mcp_flags
import plugins
from mcp_server.auth import current_principal

logger = logging.getLogger("aftercare.mcp")

SCOPES = ("read", "write", "generate")
KINDS = ("tool", "prompt", "resource")

SCOPE_NAMES = {"read": "Read", "write": "Edit", "generate": "Generate"}

# User-facing messages. Kept here so tests and docs can quote them.
NO_PRINCIPAL = "Not signed in. Connect this assistant again with a valid token."
HELD = ("account_on_hold: this account can't be used right now. Open the App Aftercare web app "
        "to see why.")
MCP_LIMITED = "Too many requests from this assistant in the last minute. Try again shortly."
LLM_LIMITED = "Too many AI requests in the last minute. Try again shortly."
GENERIC = "Something went wrong on the App Aftercare side. Try again in a moment. (ref {ref})"

# Parameter names that could point a call at a user other than the token's (CORE-45).
# Compared lower-cased. A handler declaring one fails at import, so it can't ship.
FORBIDDEN_PARAMS = frozenset({
    "user", "user_id", "userid", "username", "user_name", "email", "account",
    "account_id", "owner", "owner_id", "tenant", "tenant_id", "as_user", "on_behalf_of",
})


def check_parameters(fn: Callable, name: str) -> None:
    """Refuse a handler whose signature has a user-selecting parameter."""
    bad = sorted(p for p in inspect.signature(fn).parameters if p.lower() in FORBIDDEN_PARAMS)
    if bad:
        raise ValueError(
            f"MCP handler {name!r} takes {', '.join(bad)}: a tool acts only for the user its "
            f"token belongs to and must not take a user argument (CORE-45)")


def scope_refusal(scope: str) -> str:
    return (f"This assistant token doesn't have {SCOPE_NAMES[scope]} access. Create a new "
            f"token with it on the Connect an AI assistant page.")


@dataclass
class Spec:
    """One catalogue entry."""
    name: str
    kind: str
    scope: str
    fn: Callable
    description: str
    title: Optional[str] = None
    uri: Optional[str] = None
    mime_type: Optional[str] = None
    annotations: Optional[ToolAnnotations] = None
    # (REST route function the limit is shared with, limit string) for LLM handlers.
    llm_limit: Optional[Tuple[str, str]] = None
    story: str = ""


REGISTRY: Dict[str, Spec] = {}

# The slowapi Limiter from main.py, handed over by runtime.start() (importing main here
# would be circular). Its strategy object is what the REST decorators hit.
_limiter = None


def configure(limiter) -> None:
    global _limiter
    _limiter = limiter


def _hit(limit_string: str, key: str, scope: str) -> bool:
    """One hit on the shared counters, under the same key/scope slowapi would use.

    slowapi scopes a route's counter by "<module>.<function>" of the route, keyed by
    the route's key_func value; hitting that same pair here is what makes an MCP tool
    and its REST route share one budget. No limiter configured (a unit test that never
    started the runtime) means no limit.
    """
    if _limiter is None or not _limiter.enabled:
        return True
    return _limiter.limiter.hit(parse_limit(limit_string), key, scope)


def _user_facing(exc: HTTPException) -> Optional[str]:
    """A 4xx with a string detail is a message our own modules wrote for the user. So is
    the "message" of a domain's {code, message} detail (the v2 domains, step 3 on)."""
    if not (400 <= exc.status_code < 500) or exc.status_code == 401:
        return None
    if isinstance(exc.detail, str):
        return exc.detail
    if isinstance(exc.detail, dict) and isinstance(exc.detail.get("message"), str):
        return exc.detail["message"]
    return None


async def _call_as_user(spec: Spec, fn: Callable, args, kwargs) -> Any:
    started = time.monotonic()
    principal = current_principal()
    if principal is None:
        raise ToolError(NO_PRINCIPAL)
    outcome = "ok"
    try:
        if not principal.allows(spec.scope):
            outcome = "scope"
            raise ToolError(scope_refusal(spec.scope))
        if plugins.enabled() and await run_in_threadpool(holds.has_holds, principal.user_id):
            outcome = "held"
            raise ToolError(HELD)
        if not _hit(mcp_flags.mcp_rate_limit(), f"token:{principal.token_id}", "mcp"):
            outcome = "limited"
            raise ToolError(MCP_LIMITED)
        if spec.llm_limit:
            route_scope, limit = spec.llm_limit
            limit_string = limit() if callable(limit) else limit
            if not _hit(limit_string, f"user:{principal.user_id}", route_scope):
                outcome = "limited"
                raise ToolError(LLM_LIMITED)

        with db_manager.user_context(principal.user_id, pinned=True):
            try:
                await run_in_threadpool(db_manager.ensure_user_defaults_seeded, principal.user_id)
                if inspect.iscoroutinefunction(fn):
                    result = await fn(*args, **kwargs)
                else:
                    result = await run_in_threadpool(fn, *args, **kwargs)
                if db_manager.get_current_user() != principal.user_id:
                    raise db_manager.UserContextViolation("the current user changed during the call")
                return result
            except db_manager.UserContextViolation:
                ref = uuid.uuid4().hex[:8]
                outcome = f"binding:{ref}"
                logger.error("MCP user-binding violation in %s (ref %s): token=%s user=%s",
                             spec.name, ref, principal.token_id, principal.user_id)
                raise ToolError(GENERIC.format(ref=ref)) from None
            except ToolError:
                outcome = "refused"
                raise
            except HTTPException as exc:
                message = _user_facing(exc)
                if message is not None:
                    outcome = "refused"
                    raise ToolError(message) from None
                ref = uuid.uuid4().hex[:8]
                outcome = f"error:{ref}"
                logger.error("MCP %s failed (ref %s): HTTP %s %s", spec.name, ref,
                             exc.status_code, exc.detail)
                raise ToolError(GENERIC.format(ref=ref)) from None
            except Exception as exc:  # noqa: BLE001 - every failure must become generic
                ref = uuid.uuid4().hex[:8]
                outcome = f"error:{ref}"
                logger.exception("MCP %s failed (ref %s): %s", spec.name, ref, type(exc).__name__)
                raise ToolError(GENERIC.format(ref=ref)) from None
    finally:
        logger.info("mcp %s %s token=%s user=%s outcome=%s %.0fms", spec.kind, spec.name,
                    principal.token_id, principal.user_id, outcome,
                    (time.monotonic() - started) * 1000)


def user_tool(*, scope: str, description: str, name: Optional[str] = None,
              kind: str = "tool", title: Optional[str] = None,
              read_only: bool = False, destructive: bool = False, idempotent: bool = False,
              uri: Optional[str] = None, mime_type: Optional[str] = None,
              llm_limit: Optional[Tuple[str, str]] = None, story: str = ""):
    """Register a handler in REGISTRY, wrapped so it runs as the token's user.

    `llm_limit` is (REST route scope, limit string), e.g.
    ("main._find_your_voice", LLM_RATE_LIMIT), for handlers that reach an LLM.
    """
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if kind == "resource" and not uri:
        raise ValueError("a resource needs a uri")

    def decorate(fn: Callable) -> Callable:
        spec_name = name or fn.__name__
        check_parameters(fn, spec_name)

        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            return await _call_as_user(spec, fn, args, kwargs)

        wrapper.__aftercare_user_tool__ = True  # what the guard test looks for
        annotations = None
        if kind == "tool":
            annotations = ToolAnnotations(
                title=title,
                readOnlyHint=read_only,
                destructiveHint=destructive,
                idempotentHint=idempotent,
                # No tool reaches anything outside App Aftercare.
                openWorldHint=False,
            )
        spec = Spec(name=spec_name, kind=kind, scope=scope, fn=wrapper,
                    description=" ".join(description.split()), title=title, uri=uri,
                    mime_type=mime_type, annotations=annotations,
                    llm_limit=llm_limit, story=story)
        if spec_name in REGISTRY:
            raise ValueError(f"MCP handler {spec_name!r} registered twice")
        REGISTRY[spec_name] = spec
        return wrapper

    return decorate


def allowed(spec_name: str) -> bool:
    """Whether the current principal may see a catalogue entry (for the list handlers)."""
    principal = current_principal()
    spec = REGISTRY.get(spec_name)
    return bool(principal and spec and principal.allows(spec.scope))
