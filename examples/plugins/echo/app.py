# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Locol Media
"""Echo: the reference plugin for App Aftercare's plugin contract.

A minimal webhook receiver that does everything a real plugin must, and nothing else:

- verifies every delivery's signature, timestamp and contract version (verify.py);
- deduplicates async deliveries on delivery_id (they are at least once);
- logs each event, with the password (if it was opted in) redacted;
- answers sync decisions with a configurable allow / reject / hold;
- acts as a toy LLM provider (contract 1.3): answers llm.status as ready with one
  model, and llm.generate by echoing the end of the prompt back, reversed. It's the
  quickest way to see a provider in Config Manager and drive generation with no
  model at all. Declare it with `llm_provider:` in plugins.yaml.
- acts as a toy app scanner (contract 1.4, steps and output from 1.5): offers one
  scanner, "hello", that needs nothing, accepts every scan, then reports `running`
  with two steps and some output, and a result with one info
  finding through the plugin service API. Declare it with `app_scanner: {}` and an
  `api_token_file` in plugins.yaml, and set ECHO_CORE_API_URL and ECHO_API_TOKEN_FILE.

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
    ECHO_CORE_API_URL         core's base URL, for scan reports (e.g. http://aftercare:8000)
    ECHO_API_TOKEN_FILE       file holding the plugin's service API token
"""

import html
import json
import os
import threading
import urllib.request
from collections import OrderedDict
from functools import lru_cache

from fastapi import FastAPI, Request, Response

from verify import verify_delivery

SYNC_EVENTS = {"user.registration.requested"}
SEEN_LIMIT = 10_000

app = FastAPI(title="App Aftercare echo plugin")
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


HELLO_SCANNER = {
    "id": "hello",
    "name": "Hello scanner (echo)",
    "category": "Example",
    "summary": "Finds one harmless info finding, to try My Apps without a real scanner.",
    "explanation": "The echo plugin's toy scanner. It reads nothing and contacts nothing.\n\n"
                   "It reports one info finding a moment after you run it.",
    "not_checked": "It doesn't check anything at all.",
    "needs": [],
    "questions": [{"id": "greeting", "type": "selectbox", "question": "Which greeting?",
                   "options": ["Hello", "Hi"]}],
    "defaults": {"options": {"greeting": "Hello"}, "run_now": True, "schedule": {"kind": "off"}},
}


def _scanner_configured() -> bool:
    return bool(os.environ.get("ECHO_CORE_API_URL")) and bool(os.environ.get("ECHO_API_TOKEN_FILE"))


def _scanner_catalogue() -> dict:
    if not _scanner_configured():
        return {"scanners": [{**HELLO_SCANNER, "ready": False,
                              "message": "Set ECHO_CORE_API_URL and ECHO_API_TOKEN_FILE to run it."}]}
    return {"scanners": [{**HELLO_SCANNER, "ready": True}]}


def _report(run_id: str, greeting: str) -> None:
    """Report running, then one finding, through core's plugin service API."""
    base = os.environ["ECHO_CORE_API_URL"].rstrip("/") + "/api/plugin/v1/scans/" + run_id
    with open(os.environ["ECHO_API_TOKEN_FILE"], "r", encoding="utf-8") as f:
        token = f.read().strip()

    def put(path: str, body: dict) -> None:
        request = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="PUT",
                                         headers={"Authorization": f"Bearer {token}",
                                                  "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=5) as response:
            print(f"[echo] reported {path} for run {run_id}: {response.status}")
    # Contract 1.5 (CORE-62): two plain-words steps and a little output before the result,
    # so My Apps' progress, timeline and "Scanner output" have something to show.
    output = ["echo: starting the hello scanner", "echo: looking at nothing in particular"]
    try:
        put("/status", {"status": "running", "message": "", "step": "Getting ready", "output": output[0]})
        put("/status", {"status": "running", "message": "", "step": "Saying hello", "progress": 50,
                        "output": "\n".join(output)})
        output.append("echo: found 1 thing (it's only an example)")
        put("/result", {"summary": {"info": 1}, "truncated": False, "scanner_version": "echo 1.0",
                        "message": "Checked nothing: this is the example scanner.",
                        "output": "\n".join(output),
                        "findings": [{"severity": "info", "title": f"{greeting} from the echo scanner",
                                      "location": "README.md:1", "rule_id": "echo-hello",
                                      "fix": "Nothing to fix: this is an example."}]})
    except Exception as e:  # an example: say so in the log and stop
        print(f"[echo] couldn't report run {run_id}: {type(e).__name__}")


def _scan(data: dict) -> dict:
    """Never log the target: it holds a folder path on the owner's machine."""
    if not _scanner_configured():
        return {"accepted": False, "code": "not_ready", "message": "The echo scanner isn't set up."}
    if data.get("scanner") != "hello":
        return {"accepted": False, "code": "invalid"}
    greeting = (data.get("options") or {}).get("greeting", "Hello")
    threading.Thread(target=_report, args=(str(data.get("run_id")), str(greeting)[:20]), daemon=True).start()
    return {"accepted": True}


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

    # Scanner calls (contract 1.4): core asks, the plugin answers. Not events.
    if event == "scanner.catalogue":
        print(f"[echo] scanner.catalogue {delivery_id}")
        return _scanner_catalogue()
    if event == "scan.requested":
        print(f"[echo] scan.requested {delivery_id} run={data.get('run_id')} scanner={data.get('scanner')}")
        return _scan(data)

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
