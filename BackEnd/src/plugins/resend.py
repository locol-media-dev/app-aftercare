"""Resending a hold's link from the login screen (CORE-14).

Someone whose account is held by a condition with a redeem link (e.g. an unverified
email) logs in with the right password and sees "Your account isn't ready yet". This
module lets them ask for that link again without being logged in:

1. login_user() issues a **hold session**: 32 random bytes, valid 15 minutes, only the
   SHA-256 stored in `hold_sessions`. It goes back to Web, which keeps it server-side
   in Streamlit session state, never in the page or the URL. It proves "this person
   just typed the right password" and nothing more: it can't log in, read data, or do
   anything except ask for links.
2. Pressing "Send the link again" calls the public POST /api/holds/resend-link with
   that session and the hold name. reissue() checks everything in one transaction,
   mints a fresh link (expiring the old one, as redemption.mint always does) with the
   hold's original TTL, and enqueues `user.hold.link_reissued`. That event is
   owner-only (events.py), so only the plugin that owns the hold receives the link.
   That plugin sends it.

Core never sends email. It refuses before minting when the owning plugin doesn't
subscribe to the event, so it never expires a working link without anyone to send the
new one.

Limits: the route is rate-limited per IP (main.py), and at most
MAX_LOGIN_REISSUES_PER_DAY links per account per 24 hours are issued from the login
screen, counted from `hold_redemptions` rows (issued_by='login'), so a restart doesn't
reset it. The plugin adds its own per-address email limit.
"""

import hashlib
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Optional

import plugins
import shared_db
from plugins import registry
from plugins.events import ASYNC, HoldLinkReissued
from plugins.outbox import enqueue
from plugins.redemption import mint

EVENT = "user.hold.link_reissued"
SESSION_TTL_SECONDS = 15 * 60
MAX_LOGIN_REISSUES_PER_DAY = 3
DEFAULT_TTL_HOURS = 48
MAX_TOKEN_LENGTH = 256

SENT, EXPIRED, LIMITED, UNAVAILABLE = "sent", "expired", "limited", "unavailable"


@dataclass(frozen=True)
class ReissueResult:
    status: str                         # SENT, EXPIRED, LIMITED or UNAVAILABLE
    masked_email: Optional[str] = None  # only with SENT


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def mask_email(email: str) -> str:
    """"alice@example.com" -> "a•••@example.com". Core's text, shown to the account owner."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}•••@{domain}" if domain else "•••"


def resendable_holds(user_id: str, conn: sqlite3.Connection) -> set:
    """Holds the user still has that were issued a redeem link at some point."""
    rows = conn.execute(
        """
        SELECT DISTINCT r.hold FROM hold_redemptions r
        JOIN account_holds h ON h.user_id = r.user_id AND h.name = r.hold
        WHERE r.user_id = ?
        """,
        (user_id,),
    ).fetchall()
    return {row[0] for row in rows}


def owner_can_send(hold: str) -> bool:
    """Whether the plugin owning `hold` subscribes to the reissue event."""
    if not plugins.enabled():
        return False
    owner = registry.plugin_owning_hold(hold)
    return bool(owner) and any(s.event == EVENT and s.mode == ASYNC for s in owner.subscriptions)


def issue_hold_session(user_id: str, conn: sqlite3.Connection) -> str:
    """A new hold session for `user_id`, on the caller's connection. Clears their expired ones."""
    now = time.time()
    conn.execute("DELETE FROM hold_sessions WHERE user_id = ? AND expires_at <= ?", (user_id, now))
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO hold_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        (_hash(token), user_id, now + SESSION_TTL_SECONDS),
    )
    return token


def reissue(session_token: str, hold: str) -> ReissueResult:
    """Mint and send a fresh link for `hold`, if the session and limits allow it."""
    if not isinstance(session_token, str) or not session_token or len(session_token) > MAX_TOKEN_LENGTH:
        return ReissueResult(EXPIRED)
    if not isinstance(hold, str) or not hold:
        return ReissueResult(EXPIRED)

    now = time.time()
    with shared_db.connection() as conn:
        row = conn.execute(
            "SELECT user_id FROM hold_sessions WHERE token_hash = ? AND expires_at > ?",
            (_hash(session_token), now),
        ).fetchone()
        if row is None:
            return ReissueResult(EXPIRED)
        user_id = row[0]
        if hold not in resendable_holds(user_id, conn):
            return ReissueResult(EXPIRED)
        if not owner_can_send(hold):
            return ReissueResult(UNAVAILABLE)

        issued_today = conn.execute(
            """
            SELECT COUNT(*) FROM hold_redemptions
            WHERE user_id = ? AND issued_by = 'login' AND created_at > ?
            """,
            (user_id, now - 86400),
        ).fetchone()[0]
        if issued_today >= MAX_LOGIN_REISSUES_PER_DAY:
            return ReissueResult(LIMITED)

        latest = conn.execute(
            """
            SELECT ttl_hours FROM hold_redemptions WHERE user_id = ? AND hold = ?
            ORDER BY created_at IS NULL, created_at DESC LIMIT 1
            """,
            (user_id, hold),
        ).fetchone()
        ttl_hours = latest[0] if latest and latest[0] else DEFAULT_TTL_HOURS

        username, email = conn.execute(
            "SELECT username, email FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        url = mint(user_id, hold, ttl_hours, conn, issued_by="login")
        enqueue(EVENT, HoldLinkReissued(
            user_id=user_id, username=username, email=email, hold=hold,
            redeem_links={hold: url},
        ), conn)

    print(f"[PLUGINS] hold link reissued from login user={user_id} hold={hold}")
    return ReissueResult(SENT, masked_email=mask_email(email))
