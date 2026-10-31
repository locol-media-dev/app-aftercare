"""Delivery signatures (CORE-02): the reference sign/verify pair plugins copy."""

import hashlib
import hmac

from plugins.signing import MAX_SKEW_SECONDS, sign, verify

SECRET = b"k" * 40
BODY = b'{"event":"user.registered"}'


def test_signature_matches_the_documented_construction():
    # The formula docs/plugins.md gives, computed independently.
    expected = hmac.new(SECRET, b"1700000000." + BODY, hashlib.sha256).hexdigest()
    assert sign(SECRET, 1700000000, BODY) == f"v1={expected}"


def test_verify_accepts_a_fresh_signature():
    assert verify(SECRET, "1700000000", sign(SECRET, 1700000000, BODY), BODY, now=1700000010)


def test_verify_rejects_tampering_staleness_and_garbage():
    signature = sign(SECRET, 1700000000, BODY)
    assert not verify(SECRET, "1700000000", signature, BODY + b" ", now=1700000000)
    assert not verify(b"x" * 40, "1700000000", signature, BODY, now=1700000000)
    assert not verify(SECRET, "1700000000", signature, BODY, now=1700000000 + MAX_SKEW_SECONDS + 1)
    assert not verify(SECRET, "1700000001", signature, BODY, now=1700000000)  # timestamp is in the MAC
    assert not verify(SECRET, "soon", signature, BODY, now=1700000000)
    assert not verify(SECRET, "1700000000", None, BODY, now=1700000000)
