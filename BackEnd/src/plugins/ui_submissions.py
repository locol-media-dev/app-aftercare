"""Accepting one UI action submission and queueing it for its plugin (CORE-20, CORE-21).

Kept apart from ui_actions.py, which the registry imports: this module needs the
outbox, and the outbox imports the registry.

Core keeps no copy of a submission beyond the outbox row. That row is encrypted, and
purged after AFTERCARE_PLUGINS_OUTBOX_RETENTION_DAYS once delivered or dead. The plugin
decides what to keep. Core shouldn't accumulate data whose purpose only the plugin
knows.
"""

from dataclasses import dataclass

import shared_db
from plugins import outbox
from plugins.events import UiActionSubmitted
from plugins.ui_actions import EVENT, UiAction, clean_screen, confirmation_for, new_submission_id, validate


class NotDeliverable(RuntimeError):
    """The action exists, but nothing would receive the submission (e.g. the account vanished)."""


@dataclass(frozen=True)
class Accepted:
    submission_id: str
    confirmation: str


def submit(user_id: str, action: UiAction, screen, values) -> Accepted:
    """Validate, then write the outbox row in one shared-DB transaction.

    Raises ui_actions.InvalidSubmission (shown to the user) or NotDeliverable.
    """
    cleaned = validate(action, values)
    submission_id = new_submission_id()
    with shared_db.connection() as conn:
        row = conn.execute("SELECT username, email FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise NotDeliverable("account not found")
        username, email = row
        written = outbox.enqueue(
            EVENT,
            UiActionSubmitted(submission_id=submission_id, action=action.id, user_id=user_id,
                              username=username, email=email, screen=clean_screen(screen),
                              values=cleaned),
            conn,
            recipient=action.plugin,
        )
        if written == 0:
            # The registry only offers actions whose plugin subscribes, so this means
            # plugins were switched off between page load and submit.
            raise NotDeliverable("no subscriber")
    print(f"[PLUGINS] ui action {action.plugin}/{action.id} submitted by user={user_id} "
          f"submission={submission_id}")
    return Accepted(submission_id, confirmation_for(action, email))
