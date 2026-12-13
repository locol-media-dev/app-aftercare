"""Conventions every /api/v2 router shares (04a §5 "Conventions for every endpoint").

- Writes to a versioned aggregate (the business profile, a project's idea list) need
  If-Match with the version the client read: none is 428 precondition_required, a stale
  one 412 version_mismatch with the current version (the domain decides that).
  MCP tools call the domain services directly and act on what is stored at that moment,
  so the rule is enforced here, at the HTTP edge, where a client can hold an old copy.
- Lists take ?limit=&cursor= and return {items, next_cursor}. The cursor is opaque to
  clients: today it is a position in the list, base64-encoded.
"""
import base64
from typing import Optional

from fastapi import Header, HTTPException, Query

MAX_LIMIT = 200


def require_if_match(if_match: Optional[str] = Header(None)) -> str:
    """A FastAPI dependency: the If-Match value, or 428 when the client sent none.

    Declare it after `Depends(ensure_user_context)`: FastAPI resolves dependencies in
    order, and a request without a token must be told 401, not 428 (A-001).
    """
    if if_match is None or not if_match.strip():
        raise HTTPException(status_code=428, detail={
            "code": "precondition_required",
            "message": "Send If-Match with the version you loaded (it is in the ETag of the read)."})
    return if_match


class Page:
    """?limit=&cursor= as a dependency. No limit means the whole list."""

    def __init__(self, limit: Optional[int] = Query(None, ge=1, le=MAX_LIMIT),
                 cursor: Optional[str] = Query(None, max_length=200)):
        self.limit = limit
        self.start = _decode(cursor) if cursor else 0

    def apply(self, result: dict, key: str = "items") -> dict:
        items = result.get(key) or []
        if self.limit is None:
            return {**result, key: items[self.start:], "next_cursor": None}
        end = self.start + self.limit
        return {**result, key: items[self.start:end],
                "next_cursor": _encode(end) if end < len(items) else None}


def _encode(position: int) -> str:
    return base64.urlsafe_b64encode(f"p{position}".encode()).decode().rstrip("=")


def _decode(cursor: str) -> int:
    try:
        text = base64.urlsafe_b64decode((cursor + "=" * (-len(cursor) % 4)).encode()).decode()
        if not text.startswith("p"):
            raise ValueError
        position = int(text[1:])
        if position < 0:
            raise ValueError
        return position
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=422, detail={"code": "invalid_cursor",
                                                     "message": "That cursor isn't one this list gave out."})
