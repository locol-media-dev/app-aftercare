"""The password rule every deployment applies at registration (CORE-13).

Two operator settings, read once per process:

    AFTERCARE_PASSWORD_MIN_LENGTH   default 6     characters
    AFTERCARE_PASSWORD_MAX_LENGTH   default 64    characters

"Characters" are Unicode code points after NFKC normalisation, which is how people
count: an accented letter typed as one key is one character, however it was encoded.
Normalisation is only used for counting. The password itself is hashed exactly as
typed.

On top of the configurable maximum there is a fixed one: **72 bytes of UTF-8**. bcrypt
only uses the first 72 bytes, and bcrypt 5 raises ValueError beyond them, which used to
surface as "Registration failed (ref: …)" for what is a fixable input problem. It isn't
configurable because nothing above it can work. A 60-character password of emoji fits
the character limit but not the byte limit, so it gets its own message.

Invalid settings never stop the service and never switch the check off: both values
fall back to the defaults, with one [ERROR] line. Web parses the same two variables
for its form hint (Web/src/aftercare-lib/apiClient.py), with the same rules, so the hint
and the check agree. BackEnd and Web share a container, so one declaration reaches
both (CLAUDE.md §4.10).

Cloud deployments add stronger rules (a higher minimum, common and breached passwords)
through a plugin. This is the floor beneath it, and the default minimum is deliberately
low: 6 rather than NIST's 8, so a single-person or development install isn't made to
invent a long password for an account only its owner uses (the QA suite's default
account is `user01` / `user01`). A deployment that needs more raises the setting or
runs the password-policy plugin, which refuses to go below 8 itself.
"""

import os
import unicodedata
from functools import lru_cache
from typing import NamedTuple

DEFAULT_MIN_LENGTH = 6
DEFAULT_MAX_LENGTH = 64
LIMIT_CEILING = 1024
BCRYPT_MAX_BYTES = 72

EMPTY = "Please enter a password."
TOO_MANY_BYTES = "Use at most 72 bytes; that's 72 plain letters, or fewer with accents or emoji."


class PasswordLimits(NamedTuple):
    min_length: int
    max_length: int


@lru_cache(maxsize=1)
def limits() -> PasswordLimits:
    """The configured limits, or the defaults if the settings are missing or invalid."""
    raw_min = os.environ.get("AFTERCARE_PASSWORD_MIN_LENGTH", "").strip()
    raw_max = os.environ.get("AFTERCARE_PASSWORD_MAX_LENGTH", "").strip()
    try:
        min_length = int(raw_min) if raw_min else DEFAULT_MIN_LENGTH
        max_length = int(raw_max) if raw_max else DEFAULT_MAX_LENGTH
        if not 1 <= min_length <= max_length <= LIMIT_CEILING:
            raise ValueError
    except ValueError:
        print(
            f"[ERROR] Password length settings are invalid "
            f"(AFTERCARE_PASSWORD_MIN_LENGTH={raw_min!r}, AFTERCARE_PASSWORD_MAX_LENGTH={raw_max!r}); "
            f"they must be whole numbers with 1 <= min <= max <= {LIMIT_CEILING}. "
            f"Using {DEFAULT_MIN_LENGTH}-{DEFAULT_MAX_LENGTH}."
        )
        return PasswordLimits(DEFAULT_MIN_LENGTH, DEFAULT_MAX_LENGTH)
    return PasswordLimits(min_length, max_length)


def problems(password: str) -> list[str]:
    """Why `password` can't be used, in display order. Empty means it's fine.

    Never includes the password, or anything derived from it, in a message.
    """
    if not password or not password.strip():
        return [EMPTY]
    limit = limits()
    length = len(unicodedata.normalize("NFKC", password))
    if length < limit.min_length:
        return [f"Use at least {limit.min_length} characters."]
    if length > limit.max_length:
        return [f"Use at most {limit.max_length} characters."]
    if len(password.encode("utf-8")) > BCRYPT_MAX_BYTES:
        return [TOO_MANY_BYTES]
    return []
