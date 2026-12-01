#!/usr/bin/env python3
"""Inspect and requeue async plugin deliveries (the plugin_outbox table).

Usage:
    python3 scripts/plugin_outbox.py list [--status pending|dead|delivering|delivered|all] [--limit N]
    python3 scripts/plugin_outbox.py requeue ID [ID ...]
    (either form also takes --db PATH; default BackEnd/db/persistent_data.sqlite)

`list` prints id, plugin, event, status, attempts, next attempt and last error. It
never prints envelopes: they hold emails and redeem links, and they are encrypted at
rest anyway.

`requeue` puts *dead* rows back to pending with a fresh attempt budget, due
immediately. The running BackEnd's delivery loop picks them up within seconds. Use it
once the plugin that was failing is healthy again. Dead rows are purged after
AFTERCARE_PLUGINS_OUTBOX_RETENTION_DAYS (default 30), so that is the window.

Standard library only, so it runs inside the container as-is:

    kubectl -n aftercare exec deploy/aftercare -- python3 /app/scripts/plugin_outbox.py list --status dead

Safe alongside the running app: each command is one short transaction, with the same
busy timeout BackEnd uses.
"""

import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(REPO_ROOT, "BackEnd", "db", "persistent_data.sqlite")
STATUSES = ("pending", "delivering", "delivered", "dead")


def _when(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if epoch else "-"


def _connect(path):
    if not os.path.exists(path):
        raise SystemExit(f"No database at {path}")
    return sqlite3.connect(path, timeout=5)


def cmd_list(conn, status, limit):
    where, params = ("", []) if status == "all" else ("WHERE status = ?", [status])
    try:
        rows = conn.execute(
            f"SELECT id, plugin, event, status, attempts, next_attempt_at, last_error, created_at "
            f"FROM plugin_outbox {where} ORDER BY id LIMIT ?", (*params, limit)).fetchall()
    except sqlite3.OperationalError:
        raise SystemExit("No plugin_outbox table: plugins have never been enabled on this database.")
    if not rows:
        print(f"No {status if status != 'all' else ''} deliveries.".replace("  ", " "))
        return
    print(f"{'id':>6}  {'plugin':<20} {'event':<28} {'status':<10} {'tries':>5}  {'next attempt':<20} last error")
    for row_id, plugin, event, row_status, attempts, next_at, error, _created in rows:
        next_text = _when(next_at) if row_status == "pending" else "-"
        print(f"{row_id:>6}  {plugin:<20} {event:<28} {row_status:<10} {attempts:>5}  {next_text:<20} {error or ''}")


def cmd_requeue(conn, ids):
    placeholders = ",".join("?" for _ in ids)
    with conn:
        changed = conn.execute(
            f"UPDATE plugin_outbox SET status = 'pending', attempts = 0, last_error = NULL, "
            f"next_attempt_at = ?, updated_at = ? WHERE status = 'dead' AND id IN ({placeholders})",
            (time.time(), time.time(), *ids)).rowcount
    print(f"Requeued {changed} of {len(ids)} row(s).")
    if changed < len(ids):
        print("Only dead rows are requeued; the others were not dead (or do not exist).")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=DEFAULT_DB, help="Shared database path (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)
    list_parser = sub.add_parser("list", help="Show deliveries (never their contents)")
    list_parser.add_argument("--status", choices=STATUSES + ("all",), default="dead")
    list_parser.add_argument("--limit", type=int, default=100)
    requeue_parser = sub.add_parser("requeue", help="Retry dead deliveries by id")
    requeue_parser.add_argument("ids", nargs="+", type=int)
    args = parser.parse_args()

    conn = _connect(args.db)
    try:
        if args.command == "list":
            cmd_list(conn, args.status, args.limit)
        else:
            cmd_requeue(conn, args.ids)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
