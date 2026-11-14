"""Assistant access tokens: the credential an AI assistant uses for /api/mcp (CORE-34).

Until now the only user credential was the session JWT, which Web mints, which lasts
24 hours and which cannot be revoked (docs/jwt.md). That is right for a browser and
wrong for an assistant's config file. This is the second credential: one the user
creates by name on the Connect an AI assistant page, scopes, can revoke at any time,
and sees the last use of.

How it is kept safe:

- **Stored as a hash.** `lca_` + 32 random bytes; only the SHA-256 is kept, the same
  way redeem links are (plugins/redemption.py). bcrypt would add nothing for a 256-bit
  random secret, and a fast hash keeps the per-request lookup cheap. The token itself
  exists only in the one response that created it.
- **Shared database.** The token is what selects the user, so it must be found before
  any per-user file is opened. Nothing else about the user is stored here.
- **Scopes.** read, write and generate. generate is separate because it spends AI
  credit; a user can give an assistant read-and-edit access without it.
- **Revocation is immediate.** resolve() checks revoked_at on every request.

What this changes (recorded in docs/jwt.md §11 and security-management.md §11): sessions
no longer come only from Web's private key. Anyone who can write the shared database can
insert a token hash for any user. The same access already exposes every user's data, so
the risk is not new, but the docs must not claim otherwise.

OAuth-issued tokens (CORE-43) reuse this table with source='oauth'.
"""

import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from fastapi import HTTPException

import mcp_flags
import shared_db

TOKEN_PREFIX = "lca_"
TOKEN_BYTES = 32
# A token is lca_ + 43 base64url characters. Anything much longer is not one of ours,
# and refusing it before hashing keeps a junk header from costing more than a compare.
MAX_TOKEN_LENGTH = 200

SCOPES = ("read", "write", "generate")
EXPIRY_DAYS = (30, 90, 365)
DEFAULT_EXPIRY_DAYS = 90
MAX_NAME_LENGTH = 80
# last_used_at is written at most this often per token, so a busy assistant does not
# turn every tool call into a shared-database write.
LAST_USED_WRITE_INTERVAL = 60
# Expired and revoked rows are kept this long (so the list can show them), then purged.
PURGE_AFTER_SECONDS = 30 * 24 * 3600


@dataclass(frozen=True)
class Principal:
    """Who an assistant token speaks for, and what it may do."""
    user_id: str
    token_id: str
    scopes: frozenset = field(default_factory=frozenset)
    expires_at: Optional[float] = None
    source: str = "manual"
    client_id: Optional[str] = None

    def allows(self, scope: str) -> bool:
        return scope in self.scopes


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def normalise_scopes(scopes) -> List[str]:
    """Known scopes, in canonical order. Unknown names are an error, not ignored."""
    if not scopes:
        raise HTTPException(status_code=400, detail="Choose at least one kind of access.")
    unknown = sorted(set(scopes) - set(SCOPES))
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown access: {', '.join(unknown)}.")
    return [s for s in SCOPES if s in set(scopes)]


def _live_count(conn, user_id: str, now: float) -> int:
    return conn.execute(
        """
        SELECT COUNT(*) FROM assistant_tokens
        WHERE user_id = ? AND kind = 'access' AND source = 'manual'
          AND revoked_at IS NULL AND expires_at > ?
        """,
        (user_id, now),
    ).fetchone()[0]


def _purge(conn, now: float) -> None:
    conn.execute(
        """
        DELETE FROM assistant_tokens
        WHERE (revoked_at IS NOT NULL AND revoked_at < ?) OR expires_at < ?
        """,
        (now - PURGE_AFTER_SECONDS, now - PURGE_AFTER_SECONDS),
    )


def insert(conn, *, user_id: str, name: str, scopes: List[str], ttl_seconds: float,
           kind: str = "access", source: str = "manual", client_id: Optional[str] = None,
           parent_id: Optional[str] = None) -> Dict[str, object]:
    """Insert a token row on the caller's connection and return it with the plaintext.

    The one place a token is minted, shared by the Connect page (create) and OAuth
    (CORE-43), so the format and the hashing can't drift between them.
    """
    now = time.time()
    token = new_token()
    token_id = str(uuid.uuid4())
    conn.execute(
        """
        INSERT INTO assistant_tokens
            (id, user_id, name, token_hash, scopes, kind, source, client_id, parent_id,
             created_at, last_used_at, expires_at, revoked_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL)
        """,
        (token_id, user_id, name, _hash(token), json.dumps(scopes), kind, source,
         client_id, parent_id, now, now + ttl_seconds),
    )
    return {"id": token_id, "token": token, "expires_at": now + ttl_seconds,
            "created_at": now, "scopes": scopes, "name": name}


def create(user_id: str, name: str, scopes, expires_days: int = DEFAULT_EXPIRY_DAYS) -> Dict[str, object]:
    """Create a manual token for `user_id`. The response is the only time it is shown."""
    name = (name or "").strip()
    if not name or len(name) > MAX_NAME_LENGTH:
        raise HTTPException(status_code=400,
                            detail=f"Give the token a name of 1 to {MAX_NAME_LENGTH} characters.")
    if expires_days not in EXPIRY_DAYS:
        raise HTTPException(status_code=400, detail="Choose an expiry of 30 days, 90 days or 1 year.")
    scopes = normalise_scopes(scopes)

    now = time.time()
    limit = mcp_flags.max_tokens_per_user()
    with shared_db.connection() as conn:
        _purge(conn, now)
        if _live_count(conn, user_id, now) >= limit:
            raise HTTPException(
                status_code=409,
                detail=f"You already have {limit} assistant tokens. Revoke one you no longer use first.",
            )
        return insert(conn, user_id=user_id, name=name, scopes=scopes,
                      ttl_seconds=expires_days * 24 * 3600)


def _status(row, now: float) -> str:
    if row["revoked_at"] is not None:
        return "revoked"
    if row["expires_at"] <= now:
        return "expired"
    return "active"


def list_for(user_id: str) -> List[Dict[str, object]]:
    """The user's tokens, newest first: metadata only, never the token or its hash.

    Refresh tokens (CORE-43) are an implementation detail of an OAuth connection and are
    not listed; revoking the connection's access token revokes its family.
    """
    now = time.time()
    with shared_db.connection() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT id, name, scopes, source, client_id, created_at, last_used_at,
                   expires_at, revoked_at
            FROM assistant_tokens
            WHERE user_id = ? AND kind = 'access'
            ORDER BY created_at DESC
            """,
            (user_id,),
        ).fetchall()
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "scopes": json.loads(row["scopes"]),
            "source": row["source"],
            "created_at": row["created_at"],
            "last_used_at": row["last_used_at"],
            "expires_at": row["expires_at"],
            "status": _status(row, now),
        }
        for row in rows
    ]


def revoke(user_id: str, token_id: str) -> Dict[str, object]:
    """Revoke one of the user's tokens, and any token in its OAuth family. 404 if not theirs."""
    now = time.time()
    with shared_db.connection() as conn:
        row = conn.execute(
            "SELECT id, parent_id FROM assistant_tokens WHERE id = ? AND user_id = ?",
            (token_id, user_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No assistant token with that id.")
        family = row[1] or row[0]
        conn.execute(
            """
            UPDATE assistant_tokens SET revoked_at = ?
            WHERE user_id = ? AND revoked_at IS NULL AND (id = ? OR id = ? OR parent_id = ?)
            """,
            (now, user_id, token_id, family, family),
        )
    return {"id": token_id, "status": "revoked"}


def resolve(token: Optional[str]) -> Optional[Principal]:
    """The principal for a presented access token, or None. Every failure looks the same.

    A token for a deleted or deactivated user, a revoked or expired one, a refresh
    token presented as an access token, and garbage all return None - the caller turns
    that into one identical 401, so a token reveals nothing about why it failed.
    """
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX) or len(token) > MAX_TOKEN_LENGTH:
        return None
    now = time.time()
    with shared_db.connection() as conn:
        row = conn.execute(
            """
            SELECT t.id, t.user_id, t.scopes, t.expires_at, t.last_used_at, t.source, t.client_id
            FROM assistant_tokens t
            JOIN users u ON u.id = t.user_id
            WHERE t.token_hash = ? AND t.kind = 'access' AND t.revoked_at IS NULL
              AND t.expires_at > ? AND u.is_active = 1
            """,
            (_hash(token), now),
        ).fetchone()
        if row is None:
            return None
        token_id, user_id, scopes, expires_at, last_used_at, source, client_id = row
        if last_used_at is None or now - last_used_at >= LAST_USED_WRITE_INTERVAL:
            conn.execute("UPDATE assistant_tokens SET last_used_at = ? WHERE id = ?", (now, token_id))
    try:
        scope_set = frozenset(json.loads(scopes)) & frozenset(SCOPES)
    except (ValueError, TypeError):
        return None
    return Principal(user_id=user_id, token_id=token_id, scopes=scope_set,
                     expires_at=expires_at, source=source, client_id=client_id)
