"""Account holds: named conditions that keep an existing account out of the app.

A hold says "this account exists, its password is right, but it may not be used yet",
and why. Examples are an unverified email or a place on a waitlist. A user can have
several at once, each owned by whoever placed it (a plugin's name, or "operator"), and
access returns when the last one is lifted.

Holds are separate from users.is_active on purpose. is_active stays the hard on/off
switch, and login keeps treating an inactive account exactly like an unknown one. A
hold is softer and is *explained*: login reports a held account's hold messages, but
only after the correct password, so they reveal nothing to someone guessing usernames
(user_management.login_user).

Two places enforce holds:
- login_user() refuses to authenticate a held account, so Web mints no token;
- main.ensure_user_context() refuses a token whose account gained a hold after it
  was minted (HTTP 403 "account_on_hold"). Tokens are self-contained and last 24h,
  so without this a hold placed mid-session would not bite until the token expired.
  That check only runs when plugins are enabled: in v0.2 nothing else can place a
  hold, so personal installs pay no per-request query for a table that is empty.

Storage is the shared database (shared_db.py), never a per-user file: holds are read
before any per-user context exists, and plugins list them across users.

Every function takes an optional `conn`, so a caller can make a hold part of a larger
transaction. Registration inserts the user and its holds together, so a held account
cannot end up unheld because the second insert failed. Without `conn`, each call is
its own short transaction.
"""

import base64
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional

import shared_db
from plain_text import clean_message

MAX_LIST_LIMIT = 200


@contextmanager
def _use(conn: Optional[shared_db.Connection]) -> Iterator[shared_db.Connection]:
    """Yield the caller's connection untouched, or a fresh one scoped to the block."""
    if conn is not None:
        yield conn
    else:
        with shared_db.connection() as own:
            yield own


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def place_hold(user_id: str, name: str, owner: str, message: str = "",
               conn: Optional[shared_db.Connection] = None) -> None:
    """Put hold `name` on the user, or refresh its message if it is already there.

    Placing an existing hold keeps its original owner and created_at. created_at is
    a waitlist's queue position, so re-placing must not send someone to the back.
    """
    with _use(conn) as c:
        c.execute(
            """
            INSERT INTO account_holds (user_id, name, owner, message, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (user_id, name) DO UPDATE SET message = excluded.message
            """,
            (user_id, name, owner, clean_message(message), _now()),
        )


LIFTED_BY = ("plugin", "redemption", "operator")


def lift_hold(user_id: str, name: str, conn: Optional[shared_db.Connection] = None,
              lifted_by: str = "operator") -> bool:
    """Remove hold `name` from the user. Returns False if it was not there.

    A real lift emits `user.hold.lifted` (when plugins are enabled) in the same
    transaction, so the plugin that admits or verifies people hears about it exactly
    when it happened. `lifted_by` says who did it: the owning plugin through the
    service API, a redeemed link, or an operator.
    """
    if lifted_by not in LIFTED_BY:
        raise ValueError(f"lifted_by must be one of {LIFTED_BY}")
    with _use(conn) as c:
        cursor = c.execute(
            "DELETE FROM account_holds WHERE user_id = ? AND name = ?", (user_id, name)
        )
        lifted = cursor.rowcount > 0
        if lifted:
            _emit_lifted(c, user_id, name, lifted_by)
        return lifted


def _emit_lifted(conn: shared_db.Connection, user_id: str, name: str, lifted_by: str) -> None:
    # Imported here: holds.py is used by login and every authenticated request, and
    # should not pull in the plugin machinery unless a hold is actually lifted.
    import plugins
    if not plugins.enabled():
        return
    from plugins.events import HoldLifted
    from plugins.outbox import enqueue

    user = conn.execute("SELECT username, email FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        return
    remaining = [row[0] for row in conn.execute(
        "SELECT name FROM account_holds WHERE user_id = ? ORDER BY created_at, name", (user_id,))]
    enqueue("user.hold.lifted", HoldLifted(
        user_id=user_id, username=user[0], email=user[1], hold=name,
        lifted_by=lifted_by, remaining_holds=remaining,
    ), conn)


def get_holds(user_id: str, conn: Optional[shared_db.Connection] = None) -> list[dict]:
    """All of the user's holds, oldest first, as {name, owner, message, created_at}."""
    with _use(conn) as c:
        rows = c.execute(
            """
            SELECT name, owner, message, created_at FROM account_holds
            WHERE user_id = ? ORDER BY created_at, name
            """,
            (user_id,),
        ).fetchall()
    return [
        {"name": name, "owner": owner, "message": message, "created_at": created_at}
        for name, owner, message, created_at in rows
    ]


def has_holds(user_id: str, conn: Optional[shared_db.Connection] = None) -> bool:
    """Whether the user has at least one hold. One indexed lookup (the primary key)."""
    with _use(conn) as c:
        return c.execute(
            "SELECT 1 FROM account_holds WHERE user_id = ? LIMIT 1", (user_id,)
        ).fetchone() is not None


def _encode_cursor(created_at: str, user_id: str) -> str:
    raw = json.dumps([created_at, user_id]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[str, str]:
    """Inverse of _encode_cursor. Raises ValueError on anything it did not produce."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        created_at, user_id = json.loads(base64.urlsafe_b64decode(padded))
    except Exception as e:
        raise ValueError("Invalid cursor") from e
    if not isinstance(created_at, str) or not isinstance(user_id, str):
        raise ValueError("Invalid cursor")
    return created_at, user_id


def users_with_hold(name: str, limit: int = 50, cursor: Optional[str] = None,
                    conn: Optional[shared_db.Connection] = None) -> tuple[list[dict], Optional[str]]:
    """Users holding `name`, in the order the hold was placed (oldest first).

    Returns (users, next_cursor). next_cursor is None on the last page. Each user is
    {user_id, username, email, created_at, held_since}. The cursor is opaque to
    callers: it encodes the last row's position, so pages stay stable while holds are
    being lifted, which is exactly what a waitlist admitting people from the front does.
    """
    limit = max(1, min(int(limit), MAX_LIST_LIMIT))
    params: list = [name]
    after = ""
    if cursor:
        after_created, after_user = _decode_cursor(cursor)
        after = "AND (h.created_at, h.user_id) > (?, ?)"
        params += [after_created, after_user]

    with _use(conn) as c:
        rows = c.execute(
            f"""
            SELECT u.id, u.username, u.email, u.created_at, h.created_at
            FROM account_holds h JOIN users u ON u.id = h.user_id
            WHERE h.name = ? {after}
            ORDER BY h.created_at, h.user_id
            LIMIT ?
            """,
            (*params, limit + 1),
        ).fetchall()

    page = rows[:limit]
    users = [
        {"user_id": uid, "username": username, "email": email,
         "created_at": created_at, "held_since": held_since}
        for uid, username, email, created_at, held_since in page
    ]
    next_cursor = _encode_cursor(page[-1][4], page[-1][0]) if len(rows) > limit else None
    return users, next_cursor
