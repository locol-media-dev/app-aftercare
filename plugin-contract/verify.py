# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Locol Media
"""Reference check for deliveries from App Aftercare core. Standard library only.

Copy this into your plugin (Apache-2.0 allows it, proprietary plugins included), or
use it as the specification for a port. Use it on every request your webhook
receives, before parsing the body:

    from verify import verify_delivery

    @app.post("/hook")
    async def hook(request: Request):
        body = await request.body()                  # the raw bytes, not re-serialised JSON
        if not verify_delivery(SECRET, request.headers, body):
            return Response(status_code=401)
        envelope = json.loads(body)
        ...

The signature is HMAC-SHA256 over "<X-Aftercare-Timestamp>.<raw body>" with your plugin's
signing secret, sent as "X-Aftercare-Signature: v1=<hex>". Including the timestamp in the
MAC, and refusing timestamps more than five minutes from now, stops a captured
delivery being replayed later.

Async deliveries are at least once: the same X-Aftercare-Delivery id can arrive more than
once. Deduplicate on it.
"""

import hashlib
import hmac
import time
from typing import Mapping, Optional

MAX_SKEW_SECONDS = 300
SUPPORTED_CONTRACT_MAJOR = 2


def signature_for(secret: bytes, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret, str(timestamp).encode() + b"." + body, hashlib.sha256)
    return "v1=" + mac.hexdigest()


def verify_signature(secret: bytes, timestamp_header: Optional[str], signature_header: Optional[str],
                     body: bytes, now: Optional[float] = None) -> bool:
    """True if the headers authenticate `body` and the timestamp is fresh."""
    try:
        timestamp = int(timestamp_header)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - timestamp) > MAX_SKEW_SECONDS:
        return False
    expected = signature_for(secret, timestamp, body)
    return hmac.compare_digest(expected.encode(), (signature_header or "").encode())


def contract_compatible(version_header: Optional[str], supported_major: int = SUPPORTED_CONTRACT_MAJOR) -> bool:
    """True if core's X-Aftercare-Contract-Version has the major version this plugin supports."""
    try:
        return int((version_header or "").split(".")[0]) == supported_major
    except ValueError:
        return False


def verify_delivery(secret: bytes, headers: Mapping[str, str], body: bytes,
                    now: Optional[float] = None) -> bool:
    """Signature, freshness and contract major version, in one call."""
    get = headers.get
    return (
        verify_signature(secret, get("X-Aftercare-Timestamp") or get("x-aftercare-timestamp"),
                         get("X-Aftercare-Signature") or get("x-aftercare-signature"), body, now)
        and contract_compatible(get("X-Aftercare-Contract-Version") or get("x-aftercare-contract-version"))
    )
