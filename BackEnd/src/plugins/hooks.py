"""Synchronous decision hooks: ask plugins before an action completes, and obey them.

    decision = run_decision_hook("user.registration.requested", payload)

Every plugin subscribed to the event in sync mode is called concurrently and answers

    {"decision": "allow" | "reject",
     "messages": ["Password must be at least 12 characters"],
     "holds": [{"name": "example_hold", "message": "Check your inbox.",
                "redeemable": true, "redeem_ttl_hours": 48}]}

`messages` and `holds` are optional and unknown keys are ignored. Aggregation:
- any reject rejects the action, and every rejecting plugin's messages are returned
  together, so a person sees all their password and email problems at once;
- otherwise the action proceeds with the union of the holds.

A plugin that times out, errors, answers non-2xx or answers something that is not a
decision is a *failure*, and its subscription's on_failure decides: "deny" makes it a
reject with no plugin text (the caller shows a generic "temporarily unavailable"),
"allow" makes it an allow with no holds. Which plugin failed is logged, never shown.

Plugin text is untrusted (CLAUDE.md §4.6). Messages are reduced to one line of at most
300 characters, 10 per plugin, before they leave this module. Holds a plugin does not
own (`owns_holds` in plugins.yaml) are dropped with an [ERROR], and the rest of the
answer still counts.

This is the only code path that may reveal sensitive fields (build_envelope with
reveal_sensitive=True). They exist in memory for the call and are never persisted or
logged.

Concurrency: registration already runs in a threadpool thread (main.py), so the calls
fan out on a small per-call thread pool rather than making the endpoint async. The
whole hook is bounded by AFTERCARE_PLUGINS_SYNC_BUDGET_SECONDS (default 5), which together
with core's own registration work must stay under Web's 10s register timeout
(application-architecture.md §8). A plugin still running when the budget ends counts
as a failure, and its thread is left to finish its own (shorter or equal) timeout in
the background; the request does not wait for it.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Optional

from pydantic import BaseModel

import plugins
from plain_text import clean_message
from plugins import delivery, registry
from plugins.events import SYNC, build_envelope, new_delivery_id

DEFAULT_BUDGET_SECONDS = 5.0
MAX_BUDGET_SECONDS = 9.0
MAX_MESSAGES_PER_PLUGIN = 10
MAX_HOLDS_PER_PLUGIN = 10
DEFAULT_REDEEM_TTL_HOURS = 48
MAX_REDEEM_TTL_HOURS = 168


@dataclass(frozen=True)
class HoldRequest:
    """A hold a plugin asked core to place, already checked against its ownership."""
    name: str
    owner: str
    message: str = ""
    redeemable: bool = False
    redeem_ttl_hours: int = DEFAULT_REDEEM_TTL_HOURS


@dataclass(frozen=True)
class Decision:
    allowed: bool
    messages: list = field(default_factory=list)   # from rejecting plugins, cleaned
    holds: list = field(default_factory=list)      # HoldRequest, only when allowed
    unavailable: bool = False                       # a deny-on-failure plugin failed, or config is broken


ALLOW = Decision(allowed=True)


@dataclass(frozen=True)
class _Answer:
    """One plugin's contribution, after validation."""
    decision: Optional[str]                         # "allow", "reject", or None for a failure
    messages: tuple = ()
    holds: tuple = ()


def budget_seconds() -> float:
    try:
        value = float(os.environ.get("AFTERCARE_PLUGINS_SYNC_BUDGET_SECONDS", DEFAULT_BUDGET_SECONDS))
    except ValueError:
        return DEFAULT_BUDGET_SECONDS
    return value if 0 < value <= MAX_BUDGET_SECONDS else DEFAULT_BUDGET_SECONDS


def _parse_holds(raw, plugin) -> tuple:
    if not isinstance(raw, list):
        return ()
    holds = []
    for entry in raw[:MAX_HOLDS_PER_PLUGIN]:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        name = entry["name"]
        if name not in plugin.owns_holds:
            print(f"[ERROR] [PLUGINS] {plugin.name} returned hold {clean_message(name, 64)!r} "
                  f"it does not own (owns_holds in plugins.yaml); dropped")
            continue
        ttl = entry.get("redeem_ttl_hours", DEFAULT_REDEEM_TTL_HOURS)
        if isinstance(ttl, bool) or not isinstance(ttl, int):
            ttl = DEFAULT_REDEEM_TTL_HOURS
        holds.append(HoldRequest(
            name=name,
            owner=plugin.name,
            message=clean_message(entry.get("message", "")),
            redeemable=entry.get("redeemable") is True,
            redeem_ttl_hours=max(1, min(ttl, MAX_REDEEM_TTL_HOURS)),
        ))
    return tuple(holds)


def _parse_answer(body: bytes, plugin) -> Optional[_Answer]:
    """Validate a plugin's response body. None means it was not a usable decision."""
    try:
        answer = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(answer, dict) or answer.get("decision") not in ("allow", "reject"):
        return None
    raw_messages = answer.get("messages")
    messages = []
    if isinstance(raw_messages, list):
        cleaned = (clean_message(m) for m in raw_messages)
        messages = [m for m in cleaned if m][:MAX_MESSAGES_PER_PLUGIN]
    holds = _parse_holds(answer.get("holds"), plugin) if answer["decision"] == "allow" else ()
    return _Answer(answer["decision"], tuple(messages), holds)


def _ask(subscriber: registry.Subscriber, event: str, data: BaseModel, timeout: float) -> _Answer:
    plugin, subscription = subscriber
    delivery_id = new_delivery_id()
    envelope = build_envelope(event, data, plugin, delivery_id=delivery_id, reveal_sensitive=True)
    body = json.dumps(envelope, separators=(",", ":")).encode()

    result = delivery.deliver(plugin, event, delivery_id, body, min(subscription.timeout_seconds, timeout))
    if not result.ok:
        return _Answer(None)
    parsed = _parse_answer(result.body, plugin)
    if parsed is None:
        print(f"[PLUGINS] hook plugin={plugin.name} event={event} delivery={delivery_id} "
              f"outcome=invalid_decision")
        return _Answer(None)
    return parsed


def run_decision_hook(event: str, data: BaseModel) -> Decision:
    """Ask every sync subscriber of `event` and combine their answers (see module doc)."""
    if not plugins.enabled():
        return ALLOW
    state = registry.state()
    if state.errors:
        # A broken plugins.yaml may have dropped the very plugin meant to run here.
        return Decision(allowed=False, unavailable=True)
    subscribers = registry.get_subscribers(event, SYNC)
    if not subscribers:
        return ALLOW

    budget = budget_seconds()
    started = time.monotonic()
    executor = ThreadPoolExecutor(max_workers=len(subscribers), thread_name_prefix="plugin-hook")
    try:
        futures = [executor.submit(_ask, s, event, data, budget) for s in subscribers]
        wait(futures, timeout=budget)
    finally:
        # Never block the request on a straggler; it is bounded by its own timeout.
        executor.shutdown(wait=False, cancel_futures=True)

    messages, holds, rejected, unavailable = [], {}, False, False
    for subscriber, future in zip(subscribers, futures):
        plugin, subscription = subscriber
        answer = future.result() if future.done() and not future.cancelled() and future.exception() is None \
            else _Answer(None)

        if answer.decision is None:
            if subscription.on_failure == "deny":
                print(f"[PLUGINS] hook plugin={plugin.name} event={event} failed; on_failure=deny")
                rejected = unavailable = True
            else:
                print(f"[PLUGINS] hook plugin={plugin.name} event={event} failed; on_failure=allow")
            continue
        if answer.decision == "reject":
            rejected = True
            messages += [m for m in answer.messages if m not in messages]
        else:
            for hold in answer.holds:
                holds.setdefault(hold.name, hold)

    elapsed_ms = int((time.monotonic() - started) * 1000)
    outcome = "reject" if rejected else "allow"
    print(f"[PLUGINS] hook event={event} plugins={len(subscribers)} outcome={outcome} "
          f"holds={len(holds) if not rejected else 0} elapsed_ms={elapsed_ms}")

    if rejected:
        return Decision(allowed=False, messages=messages, unavailable=unavailable)
    return Decision(allowed=True, holds=list(holds.values()))
