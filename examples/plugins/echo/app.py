# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Locol Media
"""Echo: the reference plugin for Locol Content AI's plugin contract.

A minimal webhook receiver that does everything a real plugin must, and nothing else:

- verifies every delivery's signature, timestamp and contract version (verify.py);
- deduplicates async deliveries on delivery_id (they are at least once);
- logs each event, with the password (if it was opted in) redacted;
- answers sync decisions with a configurable allow / reject / hold;
- acts as a toy LLM provider (contract 1.3): answers llm.status as ready with one
  model, and llm.generate by echoing the end of the prompt back, reversed. It's the
  quickest way to see a provider in Config Manager and drive generation with no
  model at all. Declare it with `llm_provider:` in plugins.yaml.

It prints any redeem link it receives, which makes it the quickest way to walk the
email-verification flow by hand without an email sender: register, copy the link from
this log, open it.

It is a separate program that talks to core only through the documented JSON over
HTTP (plugin-contract/). It imports nothing from core, and must not, which is what
lets a plugin built from this template live in a separate, proprietary repository.

Configuration (environment):
    ECHO_SIGNING_SECRET_FILE  file holding the plugin's signing secret (required)
    ECHO_MODE                 allow | reject | hold                     (default allow)
    ECHO_HOLD_NAME            hold to place in hold mode                (default example_hold)
    ECHO_HOLD_MESSAGE         message shown to the account owner
    ECHO_REDEEMABLE           true: ask core for a redeem link          (default true)
    ECHO_REJECT_MESSAGE       reason returned in reject mode
    ECHO_LLM_READY            false: answer llm.status as not ready      (default true)
"""

import html
import json
import os
from collections import OrderedDict
from functools import lru_cache

from fastapi import FastAPI, Request, Response

from verify import verify_delivery

SYNC_EVENTS = {"user.registration.requested"}
SEEN_LIMIT = 10_000

app = FastAPI(title="Locol echo plugin")
_seen: "OrderedDict[str, None]" = OrderedDict()


@lru_cache(maxsize=1)
def _secret() -> bytes:
    with open(os.environ["ECHO_SIGNING_SECRET_FILE"], "rb") as f:
        return f.read().strip()


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in ("true", "1", "yes")


def _first_time(delivery_id: str) -> bool:
    """Remember delivery ids (bounded), so a retried async delivery is handled once."""
    if delivery_id in _seen:
        return False
    _seen[delivery_id] = None
    if len(_seen) > SEEN_LIMIT:
        _seen.popitem(last=False)
    return True


def _decision() -> dict:
    mode = os.environ.get("ECHO_MODE", "allow").strip().lower()
    if mode == "reject":
        return {"decision": "reject",
                "messages": [os.environ.get("ECHO_REJECT_MESSAGE", "Rejected by the echo plugin.")]}
    if mode == "hold":
        return {"decision": "allow", "holds": [{
            "name": os.environ.get("ECHO_HOLD_NAME", "example_hold"),
            "message": os.environ.get("ECHO_HOLD_MESSAGE", "Check the echo plugin's log for your link."),
            "redeemable": _flag("ECHO_REDEEMABLE", "true"),
        }]}
    return {"decision": "allow"}


def _llm_status() -> dict:
    if not _flag("ECHO_LLM_READY", "true"):
        return {"ready": False, "accepts_user": True, "models": [],
                "message": "The echo provider is switched off (ECHO_LLM_READY=false)."}
    return {"ready": True, "accepts_user": True,
            "models": [{"id": "echo", "label": "Echo (reverses your prompt)"}]}


def _llm_generate(data: dict) -> dict:
    """Never log the prompt: in a real provider it holds the user's survey answers."""
    tail = (data.get("prompt") or "")[-200:]
    return {"text": f"<p>{html.escape(tail[::-1])}</p>"}


@app.post("/hook")
async def hook(request: Request):
    body = await request.body()  # raw bytes: the signature covers exactly these
    if not verify_delivery(_secret(), request.headers, body):
        print("[echo] rejected a delivery: bad signature, stale timestamp or unsupported contract version")
        return Response(status_code=401)

    envelope = json.loads(body)
    event, delivery_id = envelope.get("event"), envelope.get("delivery_id", "")
    data = dict(envelope.get("data") or {})
    if "password" in data:
        data["password"] = "<redacted>"  # never log a sensitive field

    # Provider calls (contract 1.3): core asks, the plugin answers. Not events.
    if event == "llm.status":
        print(f"[echo] llm.status {delivery_id} user={data.get('username')}")
        return _llm_status()
    if event == "llm.generate":
        print(f"[echo] llm.generate {delivery_id} user={data.get('username')} model={data.get('model')}")
        return _llm_generate(data)

    if event in SYNC_EVENTS:
        answer = _decision()
        print(f"[echo] {event} {delivery_id} data={json.dumps(data)} -> {json.dumps(answer)}")
        return answer

    if not _first_time(delivery_id):
        print(f"[echo] {event} {delivery_id} duplicate, ignored")
        return {"ok": True}
    print(f"[echo] {event} {delivery_id} data={json.dumps(data)}")
    for hold, url in (data.get("redeem_links") or {}).items():
        print(f"[echo] redeem link for {hold}: {url}")
    return {"ok": True}


@app.get("/healthz")
async def healthz():
    return {"ok": True}
