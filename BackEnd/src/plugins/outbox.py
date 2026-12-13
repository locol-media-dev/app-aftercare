"""Asynchronous plugin events: written durably with the action, delivered afterwards.

    enqueue("user.registered", payload, conn)   # inside the action's own transaction

Emitting an async event writes one row per subscribed plugin to `plugin_outbox` in the
shared database, using the caller's connection, so the event commits or rolls back
with the action that caused it (a transactional outbox: no event for a registration
that never happened, no registration whose event was lost). The request returns
without waiting for any plugin.

A background loop, started by main.py's lifespan only when plugins are enabled, picks
up due rows and sends them through delivery.deliver():

- 2xx -> delivered. Anything else -> retried with backoff (30s, 2m, 10m, 1h, then
  every 6h) up to AFTERCARE_PLUGINS_MAX_ATTEMPTS (default 8), then `dead` with an [ERROR].
- Delivery is at least once. A crash between the plugin's 2xx and the row update
  sends the event again after restart. delivery_id and the body are stored, so a
  retry is byte-identical apart from the signature timestamp, and plugins deduplicate
  on delivery_id.
- Rows for one plugin are attempted in creation order. Once one delivery to a plugin
  fails, its other due rows wait for the next poll, so a plugin that is down is not
  hammered with one timed-out request per queued event. Ordering across retries is
  not guaranteed.

What is stored: the envelope *without* sensitive fields (build_envelope is called
without reveal_sensitive, and enqueue() checks again), Fernet-encrypted at rest
because it holds emails and possibly a redeem link (db_crypto, CLAUDE.md §4.4).
Delivered and dead rows are purged after AFTERCARE_PLUGINS_OUTBOX_RETENTION_DAYS (default
30). That is also the window an operator has to requeue a dead row
(scripts/plugin-outbox).

Single replica (CLAUDE.md §4.8): rows are claimed with
`UPDATE ... SET status='delivering' WHERE id=? AND status='pending'`, so a second
process would skip rows the first already took rather than send them twice. Rows
left `delivering` by a crash are returned to `pending` when the loop starts. With
two replicas that would be wrong (one pod would reset the other's in-flight rows),
which is one more reason the deployment stays at one.
"""

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

import plugins
import shared_db
from db_crypto import UndecryptableValue, decrypt_value, encrypt_value
from plugins import delivery, registry
from plugins.events import ASYNC, CATALOGUE, build_envelope

BACKOFF_SECONDS = (30, 120, 600, 3600, 21600)
POLL_SECONDS = 2.0
BATCH_SIZE = 20
PURGE_EVERY_SECONDS = 3600

PENDING, DELIVERING, DELIVERED, DEAD = "pending", "delivering", "delivered", "dead"


def max_attempts() -> int:
    try:
        return max(1, int(os.environ.get("AFTERCARE_PLUGINS_MAX_ATTEMPTS", "8")))
    except ValueError:
        return 8


def retention_days() -> float:
    try:
        return max(1.0, float(os.environ.get("AFTERCARE_PLUGINS_OUTBOX_RETENTION_DAYS", "30")))
    except ValueError:
        return 30.0


def backoff_seconds(attempts: int) -> int:
    """Delay before the next try, after `attempts` failed attempts (>= 1)."""
    return BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS)) - 1]


# ---- enqueue ----------------------------------------------------------------

def enqueue(event: str, data: BaseModel, conn, recipient: Optional[str] = None) -> int:
    """Record `event` for every async subscriber, on the caller's connection.

    Returns the number of rows written (0 when plugins are disabled or nobody
    subscribes). The caller's transaction decides whether they persist.

    A declarer-only event (ui.action.submitted) needs `recipient`, the plugin it is
    for, and goes to that plugin alone, if it subscribes.
    """
    if not plugins.enabled():
        return 0
    spec = CATALOGUE[event]
    subscribers = registry.get_subscribers(event, ASYNC)
    if spec.declarer_only:
        if not recipient:
            raise ValueError(f"{event} is delivered to one plugin; pass recipient=")
        subscribers = [s for s in subscribers if s.plugin.name == recipient]
    elif recipient is not None:
        raise ValueError(f"{event} goes to every subscriber; recipient= is for declarer-only events")
    if spec.owner_only_field:
        # Owner-only events (a fresh redeem link, say) go to the plugin that owns the
        # hold named in the payload, never to other subscribers.
        owned = getattr(data, spec.owner_only_field)
        subscribers = [s for s in subscribers if owned in s.plugin.owns_holds]
    if not subscribers:
        return 0

    sensitive = spec.sensitive_fields
    now = time.time()
    occurred_at = datetime.now(timezone.utc).isoformat()
    for plugin, _subscription in subscribers:
        envelope = build_envelope(event, data, plugin, occurred_at=occurred_at)
        leaked = sensitive & set(envelope["data"])
        if leaked:  # build_envelope cannot do this without reveal_sensitive; never store it
            raise RuntimeError(f"refusing to store sensitive fields {sorted(leaked)} in the outbox")
        conn.execute(
            """
            INSERT INTO plugin_outbox
                (plugin, event, delivery_id, envelope, status, attempts, next_attempt_at,
                 last_error, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, ?, NULL, ?, ?)
            """,
            (plugin.name, event, envelope["delivery_id"],
             encrypt_value(json.dumps(envelope, separators=(",", ":"))),
             PENDING, now, occurred_at, now),
        )
    return len(subscribers)


# ---- delivery loop ----------------------------------------------------------

def publish(event: str, data: BaseModel) -> int:
    """Enqueue `event` on its own shared-database transaction, for a change that has
    already committed somewhere else (the user's own file). Never raises.

    The content events (contract 2.2) come from writes to the per-user database, which
    can't share a transaction with the shared one. So, unlike enqueue() on the caller's
    connection, this is "after commit": if the process dies between the user's write and
    this call, the event is lost (the write isn't). A failure here is logged and the
    request carries on: a plugin must never cost the user what they just did
    (CLAUDE.md §4.7). With plugins off it does nothing, not even open the database.
    """
    if not plugins.enabled():
        return 0
    try:
        with shared_db.connection() as conn:
            return enqueue(event, data, conn)
    except Exception as e:
        print(f"[PLUGINS] couldn't record {event}: {type(e).__name__}")
        return 0


def _finish(row_id: int, status: str, attempts: int, error, next_attempt_at: float) -> None:
    with shared_db.connection() as conn:
        conn.execute(
            """
            UPDATE plugin_outbox
            SET status = ?, attempts = ?, last_error = ?, next_attempt_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, attempts, error, next_attempt_at, time.time(), row_id),
        )


def _attempt(row) -> bool:
    """Deliver one claimed row and record the outcome. Returns True on success."""
    row_id, plugin_name, event, delivery_id, stored, attempts = row
    attempts += 1
    now = time.time()

    plugin = registry.get_plugin(plugin_name)
    subscription = next(
        (s for s in (plugin.subscriptions if plugin else ()) if s.event == event and s.mode == ASYNC),
        None,
    )
    if subscription is None:
        print(f"[ERROR] [PLUGINS] delivery plugin={plugin_name} event={event} delivery={delivery_id} "
              f"is dead: the plugin no longer subscribes to this event in plugins.yaml")
        _finish(row_id, DEAD, attempts, "plugin_not_subscribed", now)
        return False

    try:
        body = decrypt_value(stored).encode()
    except UndecryptableValue:
        print(f"[ERROR] [PLUGINS] delivery plugin={plugin_name} event={event} delivery={delivery_id} "
              f"is dead: its envelope cannot be decrypted with the current db_encryption.key")
        _finish(row_id, DEAD, attempts, "undecryptable", now)
        return False

    result = delivery.deliver(plugin, event, delivery_id, body, subscription.timeout_seconds)
    if result.ok:
        _finish(row_id, DELIVERED, attempts, None, now)
        return True

    error = result.error if result.status is None else f"{result.error} ({result.status})"
    if attempts >= max_attempts():
        print(f"[ERROR] [PLUGINS] delivery plugin={plugin_name} event={event} delivery={delivery_id} "
              f"is dead after {attempts} attempts (last error: {error})")
        _finish(row_id, DEAD, attempts, error, now)
    else:
        _finish(row_id, PENDING, attempts, error, now + backoff_seconds(attempts))
    return False


def process_due(now=None) -> int:
    """Attempt up to BATCH_SIZE due rows. Returns how many were attempted."""
    now = time.time() if now is None else now
    with shared_db.connection() as conn:
        rows = conn.execute(
            """
            SELECT id, plugin, event, delivery_id, envelope, attempts FROM plugin_outbox
            WHERE status = ? AND next_attempt_at <= ?
            ORDER BY id LIMIT ?
            """,
            (PENDING, now, BATCH_SIZE),
        ).fetchall()

    attempted, failing = 0, set()
    for row in rows:
        plugin_name = row[1]
        if plugin_name in failing:
            continue  # it just failed; leave its other rows for the next poll
        with shared_db.connection() as conn:
            claimed = conn.execute(
                "UPDATE plugin_outbox SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
                (DELIVERING, time.time(), row[0], PENDING),
            ).rowcount
        if not claimed:
            continue  # another worker took it
        attempted += 1
        if not _attempt(row):
            failing.add(plugin_name)
    return attempted


def recover() -> int:
    """Return rows a crash left mid-delivery to `pending`. Call once, before the loop."""
    with shared_db.connection() as conn:
        return conn.execute(
            "UPDATE plugin_outbox SET status = ?, updated_at = ? WHERE status = ?",
            (PENDING, time.time(), DELIVERING),
        ).rowcount


def purge(now=None) -> int:
    """Delete delivered and dead rows older than the retention period. They hold emails."""
    now = time.time() if now is None else now
    cutoff = now - retention_days() * 86400
    with shared_db.connection() as conn:
        return conn.execute(
            "DELETE FROM plugin_outbox WHERE status IN (?, ?) AND updated_at < ?",
            (DELIVERED, DEAD, cutoff),
        ).rowcount


# Housekeeping jobs other modules hang on this loop, because it's the only background
# task core has (04a §2.7): [name, every_seconds, fn, last_run]. Each fn runs in the
# threadpool, takes no arguments and returns a count for the log. In memory and single
# replica, like the loop itself (CLAUDE.md §4.8). A job's failure is logged and it's
# tried again at its next interval.
_PERIODIC: list = []


def register_periodic(name: str, every_seconds: float, fn) -> None:
    """Run `fn` from the outbox loop every `every_seconds` (first run on the first pass).

    Registering the same name again replaces the job, so a module reloaded in tests
    doesn't add a second copy.
    """
    _PERIODIC[:] = [job for job in _PERIODIC if job[0] != name]
    _PERIODIC.append([name, float(every_seconds), fn, 0.0])


async def run_periodic(now=None) -> None:
    """Run every registered job that is due."""
    now = time.time() if now is None else now
    for job in _PERIODIC:
        name, every, fn, last = job
        if now - last < every:
            continue
        job[3] = now
        try:
            count = await run_in_threadpool(fn)
            if count:
                print(f"[PLUGINS] {name}: {count}")
        except Exception as e:
            print(f"[ERROR] [PLUGINS] {name}: {type(e).__name__}")


async def run_forever() -> None:
    """The delivery loop. Started as an asyncio task by main.py's lifespan; cancelled on shutdown."""
    recovered = await run_in_threadpool(recover)
    if recovered:
        print(f"[PLUGINS] outbox: {recovered} delivery(ies) interrupted by a restart will be retried")
    last_purge = 0.0
    while True:
        attempted = 0
        try:
            attempted = await run_in_threadpool(process_due)
            if time.time() - last_purge >= PURGE_EVERY_SECONDS:
                purged = await run_in_threadpool(purge)
                if purged:
                    print(f"[PLUGINS] outbox: purged {purged} delivered/dead row(s) past retention")
                last_purge = time.time()
            await run_periodic()
        except Exception as e:
            # Never let one bad row or a locked database end the loop for good.
            print(f"[ERROR] [PLUGINS] outbox loop: {type(e).__name__}")
        # A full batch means more may be due: go again without sleeping.
        await asyncio.sleep(0 if attempted >= BATCH_SIZE else POLL_SECONDS)
