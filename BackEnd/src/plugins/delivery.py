"""The one function that sends anything to a plugin.

Every webhook, sync or async, goes through deliver(). No other module opens a
connection to a plugin, so the rules below hold everywhere:

- Redirects are never followed. A 3xx is a failed delivery. Following one would let a
  misbehaving plugin steer core at a URL egress.py never checked.
- Environment proxies are ignored (trust_env=False). An HTTP(S)_PROXY set for LLM
  traffic must not reroute signed plugin calls, or let them escape the egress rules.
- Each call has a deadline (the subscription's timeout_seconds, at most 10). httpx
  applies it to each phase (connect, write, each read), and deliver() checks the
  overall deadline between reads, so a plugin that drips bytes is cut off. The worst
  case, a read that stalls just before the deadline, is about twice the timeout. A
  response over 64 KB is a failure and is not parsed. A slow or chatty plugin cannot
  hold a registration thread hostage.
- Logs carry plugin, event, delivery id, outcome and elapsed time. Never the request
  body (it may hold a password or an email), the response body, or the signature.

Signing happens here too, so a body cannot leave unsigned: X-Aftercare-Event,
X-Aftercare-Delivery, X-Aftercare-Timestamp, X-Aftercare-Signature and X-Aftercare-Contract-Version
are set on every call (signing.py, contract.py).
"""

import threading
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from plugins.contract import PLUGIN_CONTRACT_VERSION
from plugins.registry import MAX_TIMEOUT_SECONDS, Plugin
from plugins.signing import sign

MAX_RESPONSE_BYTES = 64 * 1024
USER_AGENT = f"app-aftercare-plugins/{PLUGIN_CONTRACT_VERSION}"

_client: Optional[httpx.Client] = None
_client_lock = threading.Lock()


@dataclass(frozen=True)
class DeliveryResult:
    ok: bool                     # a 2xx arrived within the deadline and size limit
    status: Optional[int]        # HTTP status, if a response arrived at all
    body: bytes                  # the response body when ok, else b""
    error: Optional[str]         # short reason when not ok: never a body
    elapsed_ms: int


def _get_client() -> httpx.Client:
    """One pooled client for all deliveries. httpx.Client is safe to share across threads."""
    global _client
    with _client_lock:
        if _client is None:
            _client = httpx.Client(follow_redirects=False, trust_env=False)
        return _client


def close() -> None:
    """Close the pooled client (FastAPI lifespan shutdown)."""
    global _client
    with _client_lock:
        if _client is not None:
            _client.close()
            _client = None


def _log(plugin: str, event: str, delivery_id: str, outcome: str, elapsed_ms: int,
         status: Optional[int] = None) -> None:
    status_part = f" status={status}" if status is not None else ""
    print(f"[PLUGINS] delivery plugin={plugin} event={event} delivery={delivery_id} "
          f"outcome={outcome}{status_part} elapsed_ms={elapsed_ms}")


def deliver(plugin: Plugin, event: str, delivery_id: str, body: bytes,
            timeout_seconds: float, *, max_timeout: float = MAX_TIMEOUT_SECONDS,
            max_bytes: int = MAX_RESPONSE_BYTES) -> DeliveryResult:
    """POST a serialized envelope to `plugin`. Never raises; the result says what happened.

    `max_timeout` and `max_bytes` stay at 10 s and 64 KB for every event. Only an
    llm.generate provider call (plugins/llm_provider.py) passes larger ones, because
    writing a draft takes longer and returns more than a decision, and a
    scanner.catalogue call (plugins/app_scanner.py) a larger `max_bytes`, because it
    carries each scanner's explanation and questions.
    """
    timeout = max(0.1, min(float(timeout_seconds), float(max_timeout)))
    timestamp = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-Aftercare-Event": event,
        "X-Aftercare-Delivery": delivery_id,
        "X-Aftercare-Timestamp": str(timestamp),
        "X-Aftercare-Signature": sign(plugin.signing_secret.reveal(), timestamp, body),
        "X-Aftercare-Contract-Version": PLUGIN_CONTRACT_VERSION,
    }

    started = time.monotonic()
    deadline = started + timeout

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1000)

    def fail(reason: str, status: Optional[int] = None) -> DeliveryResult:
        ms = elapsed()
        _log(plugin.name, event, delivery_id, reason, ms, status)
        return DeliveryResult(False, status, b"", reason, ms)

    try:
        with _get_client().stream(
            "POST", plugin.url, content=body, headers=headers,
            timeout=httpx.Timeout(timeout),
        ) as response:
            status = response.status_code
            if 300 <= status < 400:
                return fail("redirect_not_followed", status)
            if not 200 <= status < 300:
                return fail("http_error", status)

            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                return fail("response_too_large", status)
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    return fail("response_too_large", status)
                if time.monotonic() > deadline:
                    return fail("timeout", status)
                chunks.append(chunk)
    except httpx.TimeoutException:
        return fail("timeout")
    except httpx.HTTPError as e:
        return fail(f"transport_error:{type(e).__name__}")
    except Exception as e:  # deliver() must never break the caller (CLAUDE.md §4.7)
        return fail(f"unexpected_error:{type(e).__name__}")

    if time.monotonic() > deadline:
        return fail("timeout", status)
    ms = elapsed()
    _log(plugin.name, event, delivery_id, "ok", ms, status)
    return DeliveryResult(True, status, b"".join(chunks), None, ms)
