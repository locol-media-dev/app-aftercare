"""Normalise short, untrusted, human-facing strings: hold messages, plugin reasons.

These come from plugins (CORE-04) and are shown to people by Web (CORE-10), so they
are data, never markup. This module only makes them safe to *store and carry*: one
line, no control characters, bounded length. Escaping for display is Web's job
(Web/src/aftercare-lib/plainText.py), because only the renderer knows its own syntax.
"""

import re

MAX_MESSAGE_LENGTH = 300

# C0 and C1 control characters, DEL, and the Unicode line/paragraph separators.
# Newlines and tabs are included on purpose: a message is one line.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
_SPACES = re.compile(r"\s+")


def clean_message(value, max_length: int = MAX_MESSAGE_LENGTH) -> str:
    """Return `value` as a single trimmed line of at most `max_length` characters.

    Non-strings become "" rather than their repr: a plugin that sends a number or an
    object where text belongs gets nothing displayed, not something surprising.
    """
    if not isinstance(value, str):
        return ""
    text = _CONTROL.sub(" ", value)
    text = _SPACES.sub(" ", text).strip()
    return text[:max_length].rstrip()
