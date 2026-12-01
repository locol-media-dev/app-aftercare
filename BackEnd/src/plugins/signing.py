"""HMAC signatures on outbound deliveries, so a plugin can prove a call came from core.

    X-Aftercare-Timestamp: <unix seconds>
    X-Aftercare-Signature: v1=<hex HMAC-SHA256(signing_secret, timestamp + "." + raw_body)>

The timestamp is inside the MAC so a captured delivery cannot be replayed later with a
fresh header. verify() is the reference check that docs/plugins.md and
plugin-contract/ publish, so plugin authors do not each invent their own: it compares
in constant time and rejects timestamps more than five minutes from now.
"""

import hashlib
import hmac
import time
from typing import Optional

SCHEME = "v1"
MAX_SKEW_SECONDS = 300


def sign(secret: bytes, timestamp: int, body: bytes) -> str:
    """The X-Aftercare-Signature header value for this body at this timestamp."""
    mac = hmac.new(secret, str(timestamp).encode() + b"." + body, hashlib.sha256)
    return f"{SCHEME}={mac.hexdigest()}"


def verify(secret: bytes, timestamp_header: str, signature_header: str, body: bytes,
           now: Optional[float] = None) -> bool:
    """Whether a delivery's headers authenticate `body`. False on anything malformed."""
    try:
        timestamp = int(timestamp_header)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - timestamp) > MAX_SKEW_SECONDS:
        return False
    expected = sign(secret, timestamp, body)
    return hmac.compare_digest(expected.encode(), (signature_header or "").encode())
