"""Who the current request is acting for (moved out of db_manager.py in step 2).

One ContextVar holds the current user. Every per-user database call reads it, so it is
the whole of tenancy: REST sets it in ensure_user_context, the MCP tools set it per call
with user_context(..., pinned=True), and the plugin loops set it per user they visit.

db_manager re-exports every name here, so existing imports keep working while the
modules move into domains. New code should import from aftercare_platform.tenancy.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional

# The user whose per-user database the current request reads and writes.
_current_user_id: ContextVar[Optional[str]] = ContextVar('current_user_id', default=None)

# The user a block is *pinned* to (CORE-45). Set only by user_context(..., pinned=True),
# which the MCP tools use: an assistant token speaks for exactly one user, so nothing
# reached from a tool call may switch to another user's file - not by mistake, and not
# because a model asked it to. While a pin is set, every attempt to make anyone else the
# current user raises. REST requests never pin, so their behaviour is unchanged.
#
# ContextVars are copied into run_in_threadpool workers, so the pin follows a handler
# into the thread it runs in. A worker that set it couldn't leak it back out either way.
_pinned_user_id: ContextVar[Optional[str]] = ContextVar('pinned_user_id', default=None)


class UserContextViolation(RuntimeError):
    """Code inside a pinned block tried to act as a different user (CORE-45)."""


def _check_pin(user_id: Optional[str]) -> None:
    pinned = _pinned_user_id.get()
    if pinned is not None and user_id != pinned:
        raise UserContextViolation("the current user is pinned for this call")


def set_current_user(user_id: str):
    """Set the current user context for database operations"""
    _check_pin(user_id)
    _current_user_id.set(user_id)


def get_current_user() -> Optional[str]:
    """Get the current user ID from context"""
    return _current_user_id.get()


def get_pinned_user() -> Optional[str]:
    """The user the current block is pinned to, or None outside an MCP call."""
    return _pinned_user_id.get()


def clear_current_user():
    """Clear the current user context"""
    _check_pin(None)
    _current_user_id.set(None)


@contextmanager
def user_context(user_id: str, pinned: bool = False) -> Iterator[None]:
    """Run a block as `user_id` and put the previous value back afterwards.

    For the MCP tools (mcp_server/context.py), which set the user per tool call rather
    than per HTTP request: reset() rather than set(None), so a nested or interleaved
    call can't leave the wrong user behind.

    pinned=True also fixes the user for the block (CORE-45): set_current_user(),
    a nested user_context() and get_current_user_db_path() all refuse any other user
    until the block ends. Inside an existing pin only the same user is accepted.
    """
    if not user_id:
        raise ValueError("User ID cannot be empty")
    _check_pin(user_id)
    token = _current_user_id.set(user_id)
    pin_token = _pinned_user_id.set(user_id) if pinned else None
    try:
        yield
    finally:
        if pin_token is not None:
            _pinned_user_id.reset(pin_token)
        _current_user_id.reset(token)
