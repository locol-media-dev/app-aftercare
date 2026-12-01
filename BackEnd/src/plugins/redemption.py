"""Redeemable hold links: a URL that lifts one hold when its owner opens it.

A plugin marks a hold `"redeemable": true` in its sync decision (hooks.py). Core then
mints a single-use token for it and puts `<AFTERCARE_WEB_URL>/?redeem=<token>` into the
`user.registered` event, delivered only to the plugin that owns the hold
(events.build_envelope). The plugin emails it. When the person opens it, Web calls the
public POST /api/holds/redeem, which lifts that one hold.

Core minting the link, rather than the plugin, means:
- a plugin never holds anything that unlocks accounts by itself; it only forwards
  a URL, and redemption needs the token core issued;
- a plugin needs no public ingress of its own.

Nothing here knows what a hold *means*. Email verification is the first use; any
future "accept the terms" or "confirm your phone" hold works the same way.

Tokens are 32 random bytes (URL-safe base64). Only their SHA-256 is stored, so the
table alone cannot redeem anything (CLAUDE.md §4.4). They are single-use, expire
(default 48h, at most 168h), and minting a new one for the same user and hold
invalidates earlier unused ones ("resend"). Every failure, whether unknown, expired
or already used, gets one message, so the endpoint does not reveal which tokens ever
existed.

They travel in a query string, so they appear in ingress access logs. That is
accepted for short-lived, single-use, hash-stored tokens and recorded in
security-management.md §11. Web removes the parameter from the address bar on arrival.
Redeeming does not log anyone in.
"""

import hashlib
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

import holds
import shared_db

TOKEN_BYTES = 32
MAX_TOKEN_LENGTH = 256


@dataclass(frozen=True)
class Redemption:
    ok: bool
    hold: Optional[str] = None
    remaining_holds: list = field(default_factory=list)   # [{name, message}]


INVALID = Redemption(ok=False)


def web_url() -> str:
    """Web's public origin, from AFTERCARE_WEB_URL. Empty if unset."""
    return os.environ.get("AFTERCARE_WEB_URL", "").strip().rstrip("/")


def web_url_problem() -> Optional[str]:
    """Why AFTERCARE_WEB_URL cannot be used for links, or None. The registry reports it."""
    url = web_url()
    if not url:
        return "AFTERCARE_WEB_URL (Web's public address, used in redeem links) is required when plugins are enabled"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return f"AFTERCARE_WEB_URL {url!r} must be an http(s) URL such as https://app.example.com"
    if parts.query or parts.fragment:
        return f"AFTERCARE_WEB_URL {url!r} must not carry a query string or fragment"
    return None


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


ISSUED_BY = ("registration", "plugin", "login")


def mint(user_id: str, hold: str, ttl_hours: int, conn: sqlite3.Connection,
         issued_by: str = "registration") -> str:
    """Issue a link that lifts `hold` from `user_id`, replacing any unused earlier one.

    Runs on the caller's connection, so at registration the token commits with the
    account and its holds, or not at all. Earlier unused links are expired rather than
    deleted: their rows record when links were issued, which the login-screen resend
    limit counts (plugins/resend.py). `issued_by` says who asked: registration, the
    owning plugin (service API), or the person from the login screen.
    """
    if issued_by not in ISSUED_BY:
        raise ValueError(f"issued_by must be one of {ISSUED_BY}")
    token = secrets.token_urlsafe(TOKEN_BYTES)
    now = time.time()
    conn.execute(
        "UPDATE hold_redemptions SET expires_at = 0 WHERE user_id = ? AND hold = ? AND used_at IS NULL",
        (user_id, hold),
    )
    conn.execute(
        """
        INSERT INTO hold_redemptions
            (token_hash, user_id, hold, expires_at, used_at, ttl_hours, created_at, issued_by)
        VALUES (?, ?, ?, ?, NULL, ?, ?, ?)
        """,
        (_hash(token), user_id, hold, now + ttl_hours * 3600, ttl_hours, now, issued_by),
    )
    return f"{web_url()}/?redeem={token}"


def redeem(token: str) -> Redemption:
    """Use a token: lift its hold and report what remains. INVALID on any failure."""
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        return INVALID

    with shared_db.connection() as conn:
        row = conn.execute(
            """
            SELECT user_id, hold FROM hold_redemptions
            WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?
            """,
            (_hash(token), time.time()),
        ).fetchone()
        if row is None:
            return INVALID
        user_id, hold = row
        conn.execute(
            "UPDATE hold_redemptions SET used_at = ? WHERE token_hash = ?",
            (datetime.now(timezone.utc).isoformat(), _hash(token)),
        )
        # If the hold was already lifted some other way (the plugin did it, say), the
        # link still "worked" from the person's point of view: their account is in
        # the state the link promised. Only a real lift emits user.hold.lifted.
        holds.lift_hold(user_id, hold, conn=conn, lifted_by="redemption")
        remaining = holds.get_holds(user_id, conn=conn)

    return Redemption(
        ok=True,
        hold=hold,
        remaining_holds=[{"name": h["name"], "message": h["message"]} for h in remaining],
    )
