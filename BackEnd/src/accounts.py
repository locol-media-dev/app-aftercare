"""Deleting accounts that never got in (CORE-15).

A plugin that holds an account from registration, the email-verification plugin say,
may delete it once it judges it abandoned. That frees the username and removes the
email, so a sign-up with a mistyped address doesn't keep the name forever. The
operator must opt each plugin in (`may_delete_held_accounts: true` in plugins.yaml),
and the account must:

- hold at least one hold owned by the calling plugin;
- never have logged in (`last_login IS NULL`), so it was never used;
- have no Bifrost virtual key. Bifrost identity is the username and core can't delete
  a Bifrost customer yet, so a reused username would otherwise inherit the old key
  and its spend.

The checks and the deletion of shared rows happen in one transaction, so a hold being
lifted or a first login can't slip in between. `user.deleted` is enqueued in the same
transaction, so every subscribed plugin can purge its own data. The per-user database
file is removed after commit. If that fails, the account is still gone (user ids are
UUIDv7 and never reused) and the leftover file is logged for the operator.

Core never deletes active accounts. There is no user-initiated deletion here either;
that would be a separate, larger story.
"""

import os
from typing import Optional

import shared_db

OK = "deleted"
NOT_FOUND = "not_found"
NOT_PERMITTED = "not_permitted"
NO_OWNED_HOLD = "no_owned_hold"
HAS_LOGGED_IN = "has_logged_in"
PROVISIONED = "provisioned"


def delete_never_admitted_account(user_id: str, plugin) -> str:
    """Delete `user_id` on behalf of `plugin` if every guard allows it. Returns a status code."""
    from bifrost_manager import is_provisioned
    from db_manager import get_user_db_path
    from plugins.events import UserDeleted
    from plugins.outbox import enqueue

    if not getattr(plugin, "may_delete_held_accounts", False):
        return NOT_PERMITTED

    with shared_db.connection() as conn:
        row = conn.execute("SELECT last_login FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            return NOT_FOUND
        owned = conn.execute(
            f"SELECT 1 FROM account_holds WHERE user_id = ? AND name IN ({','.join('?' * len(plugin.owns_holds))}) LIMIT 1",
            (user_id, *sorted(plugin.owns_holds)),
        ).fetchone() if plugin.owns_holds else None
        if owned is None:
            return NO_OWNED_HOLD
        if row[0] is not None:
            return HAS_LOGGED_IN
        if is_provisioned(user_id):
            return PROVISIONED

        for statement in (
            "DELETE FROM account_holds WHERE user_id = ?",
            "DELETE FROM hold_redemptions WHERE user_id = ?",
            "DELETE FROM hold_sessions WHERE user_id = ?",
            "DELETE FROM users WHERE id = ?",
        ):
            conn.execute(statement, (user_id,))
        enqueue("user.deleted", UserDeleted(user_id=user_id, deleted_by=plugin.name), conn)

    print(f"[PLUGINS] account deleted user={user_id} by={plugin.name} reason=expired_hold")
    _remove_user_files(get_user_db_path(user_id))
    return OK


def _remove_user_files(path: str) -> Optional[str]:
    """Remove a deleted user's database file and SQLite side files. Logs, never raises."""
    for candidate in (path, path + "-journal", path + "-wal", path + "-shm"):
        try:
            if os.path.exists(candidate):
                os.remove(candidate)
        except OSError as e:
            print(f"[ERROR] [PLUGINS] could not remove {candidate} for a deleted account "
                  f"({type(e).__name__}); remove it by hand")
            return candidate
    return None
