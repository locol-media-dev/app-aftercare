"""App-scanner plugins: the adapter to plugins that scan users' apps (CORE-57, CORE-58,
contract 1.4).

Since v2 step 7 this module only talks to plugins (04a §2.7, L-19): the catalogue,
request_scan(), browse_folders() and the plugin's reports. What a setting may be, the
board, and when a run starts are D4's (domains/app_health/service.py).

A plugin declared with `app_scanner: {}` in plugins.yaml offers one or more scanners.
Core names none of them: what a scanner checks, what it needs, its option questions
and their defaults all come from the plugin's own answer to `scanner.catalogue`. A
guard test fails if core's code names a real scanner (tests/test_no_scanner_names.py).

The calls core makes (signed sync POSTs of the usual envelope, events.py):

- scanner.catalogue {user_id} -> {scanners: [...]}                       3 s, 256 KB
- scan.requested    {run_id, user_id, app_id, scanner, trigger, target, options}
                    -> {accepted: true} | {accepted: false, code, message}  3 s
- scanner.folders   {user_id, path?} -> {folders: [{name, path}], parent, truncated, message}
                    3 s, 256 KB (contract 2.1, CORE-70: 📁 Browse… in the App survey)

and the async events each app_scanner plugin receives for its own scanners only
(declarer_only, subscribed implicitly by registry.py): app.scanner.configured,
app.scanner.removed and app.deleted. They carry ids and the schedule, never answers,
paths or addresses.

Scans are asynchronous. D4 creates the run (domains/app_health/service.py), asks the plugin, and the
plugin reports progress and the result later through the plugin service API
(service_api.py, which calls report_status() / report_result() here). A scheduled scan
starts on the plugin's side (it keeps the clock; core has no timer) by asking core for
a run (scheduled_run()), which answers only if that scanner is still on with a schedule
for that app, and hands back the app's *current* target.

Writes from a plugin into a user's database. A first for the plugin service API, and
kept narrow: the plugin names a run id core issued to *it*; the shared scan_run_index
says whose run it is; that user is pinned for the call (db_manager.user_context,
CORE-45, in service.on_users_run), and only that run's rows change.

Rules kept here:
- Plugin text is data: names, summaries, explanations, questions and messages are
  cleaned to plain text and capped. Web escapes them again.
- A failing plugin never breaks a page: no catalogue means no scanners from it.
- The catalogue is cached per (plugin, user) for CATALOGUE_TTL_SECONDS in process
  memory (one replica, CLAUDE.md §4.8).
"""

import base64
import json
import os
import re
import threading
import time
import uuid
from typing import Optional, Tuple

from plain_text import clean_message
from plugins import delivery, registry
from plugins.events import ScanRequested, ScannerCatalogueRequested, ScannerFoldersRequested, build_envelope
# The settings rules are D4's (domains/app_health/model.py); the catalogue's defaults are
# read with them so a default can't be one the Scanners tab would refuse. REFUSAL_CODES
# is re-exported for the contract spec.
from domains.app_health.model import REFUSAL_CODES, validate_options, validate_schedule  # noqa: F401

CATALOGUE_CALL = "scanner.catalogue"
SCAN_CALL = "scan.requested"
CATALOGUE_TIMEOUT_SECONDS = 3
CATALOGUE_TTL_SECONDS = 300
CATALOGUE_MAX_BYTES = 256 * 1024
SCAN_TIMEOUT_SECONDS = 3
SCAN_MAX_BYTES = 16 * 1024
FOLDERS_CALL = "scanner.folders"
FOLDERS_TIMEOUT_SECONDS = 3
FOLDERS_MAX_BYTES = 256 * 1024
MAX_FOLDERS = 500
FOLDER_NAME_LIMIT = 255
FOLDER_PATH_LIMIT = 500   # apps.PATH_LIMIT: a picked folder must be a savable answer
NO_FOLDERS = "Browsing isn't available. Type the folder's full path instead."

MAX_SCANNERS = 20
MAX_QUESTIONS = 12
MAX_OPTIONS = 20
LIMITS = {"name": 60, "category": 40, "summary": 300, "explanation": 2000, "not_checked": 300,
          "message": 300, "question": 200, "help": 500, "option": 100}
NEEDS = ("code", "url")
QUESTION_TYPES = {"text_input": "text", "selectbox": "select", "multiselect": "multiselect"}

_SCANNER_ID = re.compile(r"^[a-z0-9-]{1,40}$")
_QUESTION_ID = re.compile(r"^[a-z0-9_]{1,40}$")
_FULL_ID = re.compile(r"^([a-z0-9-]{1,63})/([a-z0-9-]{1,40})$")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

_cache: dict = {}
_cache_lock = threading.Lock()


# ---- helpers ------------------------------------------------------------------

def available() -> bool:
    """Whether any app_scanner plugin is declared. My Apps exists only then (CORE-56)."""
    return bool(registry.get_app_scanners())


def install_timezone() -> str:
    """The time zone schedules run in: the install's TZ, as the plugin sees it too."""
    return os.environ.get("TZ", "").strip() or "UTC"


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def full_id(plugin_name: str, scanner_id: str) -> str:
    return f"{plugin_name}/{scanner_id}"


def split_id(value: str) -> Optional[Tuple[str, str]]:
    match = _FULL_ID.match(value or "")
    return (match.group(1), match.group(2)) if match else None


def plugin_names() -> list:
    """The declared app_scanner plugins, by name (each gets app.deleted)."""
    return [p.name for p in registry.get_app_scanners()]


def _clean_text(value, limit: int) -> str:
    """Plain text that may keep line breaks (an explanation). Control characters go."""
    if not isinstance(value, str):
        return ""
    text = _CONTROL.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:limit]


def _call(plugin, event: str, data, timeout: float, max_bytes: int) -> Optional[dict]:
    """One signed scanner call. The JSON object it answered, or None on any failure."""
    delivery_id = str(uuid.uuid4())
    envelope = build_envelope(event, data, plugin, delivery_id=delivery_id)
    body = json.dumps(envelope, separators=(",", ":")).encode()
    try:
        result = delivery.deliver(plugin, event, delivery_id, body, timeout, max_bytes=max_bytes)
    except Exception as e:  # a scanner must never break the page that asked (§4.7)
        print(f"[PLUGINS] scanner plugin={plugin.name} call={event} outcome=unexpected_error:{type(e).__name__}")
        return None
    if not result.ok:
        return None
    try:
        answer = json.loads(result.body)
    except (ValueError, UnicodeDecodeError):
        answer = None
    if not isinstance(answer, dict):
        print(f"[PLUGINS] scanner plugin={plugin.name} call={event} delivery={delivery_id} outcome=invalid_answer")
        return None
    return answer


def request_scan(plugin_name: str, request: ScanRequested) -> Optional[dict]:
    """scan.requested to the scanner's plugin: its answer ({accepted: ...}), or None when
    the plugin isn't declared any more or didn't answer. D4 decides what that means."""
    plugin = registry.get_plugin(plugin_name)
    if plugin is None:
        return None
    return _call(plugin, SCAN_CALL, request, SCAN_TIMEOUT_SECONDS, SCAN_MAX_BYTES)


# ---- the catalogue ----------------------------------------------------------------

def _parse_condition(raw, earlier: set) -> Optional[dict]:
    if not isinstance(raw, dict) or raw.get("field") not in earlier:
        return None
    value = raw.get("value")
    if isinstance(value, str):
        return {"field": raw["field"], "value": value[:LIMITS["option"]]}
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return {"field": raw["field"], "value": [v[:LIMITS["option"]] for v in value[:MAX_OPTIONS]]}
    return None


def _parse_questions(raw) -> list:
    if not isinstance(raw, list):
        return []
    questions, seen = [], set()
    for entry in raw[:MAX_QUESTIONS]:
        if not isinstance(entry, dict):
            continue
        qid, qtype = entry.get("id"), entry.get("type", "text_input")
        if not isinstance(qid, str) or not _QUESTION_ID.match(qid) or qid in seen or qtype not in QUESTION_TYPES:
            continue
        options = []
        if qtype != "text_input":
            for option in entry.get("options") or []:
                text = clean_message(option, LIMITS["option"]) if isinstance(option, str) else ""
                if text and text not in options:
                    options.append(text)
            options = options[:MAX_OPTIONS]
            if not options:
                continue
        question = clean_message(entry.get("question"), LIMITS["question"])
        if not question:
            continue
        questions.append({
            "id": qid, "question": question, "help": clean_message(entry.get("help"), LIMITS["help"]),
            "type": QUESTION_TYPES[qtype], "options": options,
            "required": entry.get("required") is True,
            "only_if": _parse_condition(entry.get("conditional_on"), seen),
        })
        seen.add(qid)
    return questions


def _parse_scanner(plugin_name: str, raw) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    sid = raw.get("id")
    name = clean_message(raw.get("name"), LIMITS["name"])
    if not isinstance(sid, str) or not _SCANNER_ID.match(sid) or not name:
        return None
    needs = [n for n in NEEDS if isinstance(raw.get("needs"), list) and n in raw["needs"]]
    questions = _parse_questions(raw.get("questions"))
    defaults = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    schedule, problem = validate_schedule(defaults.get("schedule"))
    default_options, _ = validate_options(questions, defaults.get("options"), use_defaults=False)
    return {
        "id": full_id(plugin_name, sid),
        "plugin": plugin_name,
        "scanner": sid,
        "name": name,
        "category": clean_message(raw.get("category"), LIMITS["category"]) or "Other",
        "summary": clean_message(raw.get("summary"), LIMITS["summary"]),
        "explanation": _clean_text(raw.get("explanation"), LIMITS["explanation"]),
        "not_checked": clean_message(raw.get("not_checked"), LIMITS["not_checked"]),
        "needs": needs,
        "questions": questions,
        "defaults": {
            "options": default_options,
            "run_now": defaults.get("run_now") is True,
            "schedule": schedule if problem is None else {"kind": "off"},
        },
        "ready": raw.get("ready", True) is not False,
        "message": clean_message(raw.get("message"), LIMITS["message"]),
    }


def _fetch_catalogue(plugin, user_id: str) -> list:
    answer = _call(plugin, CATALOGUE_CALL, ScannerCatalogueRequested(user_id=user_id),
                   CATALOGUE_TIMEOUT_SECONDS, CATALOGUE_MAX_BYTES)
    if answer is None or not isinstance(answer.get("scanners"), list):
        return []
    scanners, seen = [], set()
    for raw in answer["scanners"][:MAX_SCANNERS]:
        scanner = _parse_scanner(plugin.name, raw)
        if scanner and scanner["id"] not in seen:
            seen.add(scanner["id"])
            scanners.append(scanner)
    return scanners


def catalogue_for(user_id: str) -> list:
    """Every scanner the declared app_scanner plugins offer this user. Never raises."""
    out = []
    now = time.monotonic()
    for plugin in registry.get_app_scanners():
        key = (plugin.name, user_id)
        with _cache_lock:
            cached = _cache.get(key)
        if cached and cached[0] > now:
            out.extend(cached[1])
            continue
        scanners = _fetch_catalogue(plugin, user_id)
        with _cache_lock:
            _cache[key] = (now + CATALOGUE_TTL_SECONDS, scanners)
        out.extend(scanners)
    return out


def find_scanner(user_id: str, scanner_full_id: str) -> Optional[dict]:
    return next((s for s in catalogue_for(user_id) if s["id"] == scanner_full_id), None)


# ---- folders (📁 Browse…, CORE-70) -------------------------------------------------

def _clean_folder_path(value) -> Optional[str]:
    """A plugin-supplied folder path that would pass the App survey's own check, or None."""
    from domains.app_health import apps
    if not isinstance(value, str) or _CONTROL.search(value):
        return None
    value = value.strip()
    if not value or len(value) > FOLDER_PATH_LIMIT or apps.bad_folder_path(value):
        return None
    return value


def _parse_folders(answer: dict) -> Optional[dict]:
    """A plugin's scanner.folders answer, cleaned, or None when it didn't give one (a
    plugin built for contract 2.0 answers {ok: true} to a call it doesn't know)."""
    if not isinstance(answer.get("folders"), list):
        return None
    folders, seen = [], set()
    for raw in answer["folders"]:
        if len(folders) >= MAX_FOLDERS:
            break
        if not isinstance(raw, dict):
            continue
        path = _clean_folder_path(raw.get("path"))
        if path is None or path in seen:
            continue
        seen.add(path)
        folders.append({"name": clean_message(raw.get("name"), FOLDER_NAME_LIMIT) or path, "path": path})
    return {
        "folders": folders,
        "parent": _clean_folder_path(answer.get("parent")),
        "truncated": answer.get("truncated") is True or len(answer["folders"]) > MAX_FOLDERS,
        "message": clean_message(answer.get("message"), LIMITS["message"]),
    }


def browse_folders(user_id: str, path: Optional[str]) -> dict:
    """📁 Browse…: folders the owner may pick for an app's code. Never raises.

        {path, folders: [{name, path}], parent, truncated, message, available}

    - No path: every app_scanner plugin's allowed roots, merged.
    - A path: the folders directly inside it, from the first plugin that can list it.

    Core can't see the owner's disk (CORE-56), so it passes the path through and checks
    only the *form* of what comes back: each path must be one the App survey would
    accept. Whether a picked folder may be scanned is still decided per run by the
    plugin. Not cached: a folder made a moment ago should show up.
    """
    from domains.app_health import apps
    path = (path or "").strip() or None
    out = {"path": path, "folders": [], "parent": None, "truncated": False, "message": "", "available": False}
    if path:
        problem = apps.bad_folder_path(path)
        if problem:
            return {**out, "available": True, "message": problem}
    request = ScannerFoldersRequested(user_id=user_id, path=path)
    messages = []
    for plugin in registry.get_app_scanners():
        answer = _call(plugin, FOLDERS_CALL, request, FOLDERS_TIMEOUT_SECONDS, FOLDERS_MAX_BYTES)
        parsed = _parse_folders(answer) if answer is not None else None
        if parsed is None:
            continue
        out["available"] = True
        if parsed["message"]:
            messages.append(parsed["message"])
        if path:
            # An empty folder is an answer; a message with nothing listed is a refusal,
            # and another plugin may know the path.
            if parsed["folders"] or not parsed["message"]:
                return {**out, **parsed, "path": path}
            continue
        seen = {f["path"] for f in out["folders"]}
        out["folders"] += [f for f in parsed["folders"] if f["path"] not in seen][:MAX_FOLDERS - len(out["folders"])]
        out["truncated"] = out["truncated"] or parsed["truncated"]
    if not out["available"]:
        out["message"] = NO_FOLDERS
    elif path or not out["folders"]:
        out["message"] = messages[-1] if messages else ""
    return out


# ---- the plugin's side (service_api.py) ----------------------------------------------

def _on_users_run(plugin, run_id: str, action):
    from domains.app_health import service
    return service.on_users_run(plugin.name, run_id, action)


def scheduled_run(plugin, user_id: str, app_id: str, scanner_id: str) -> Optional[dict]:
    """A run for a due schedule: {run_id, target, options}, or None (not_scheduled).
    D4 decides (service.scheduled_run); the plugin is named by its token."""
    from domains.app_health import service
    return service.scheduled_run(plugin.name, user_id, app_id, scanner_id)


def report_status(plugin, run_id: str, status: str, message: str, step: Optional[str] = None,
                  progress: Optional[int] = None, output: Optional[str] = None) -> Optional[dict]:
    from domains.app_health import scans

    def action(conn):
        pruned = scans.report_status(conn, run_id, status, clean_message(message),
                                     step=clean_message(step, scans.STEP_LIMIT) if step else None,
                                     progress=progress, output=output)
        return pruned, scans.get_run(conn, run_id)
    try:
        return _on_users_run(plugin, run_id, action)
    except KeyError:
        return None


def report_result(plugin, run_id: str, summary: dict, findings: list, truncated: bool,
                  scanner_version: str, message: str = "", output: Optional[str] = None) -> Optional[dict]:
    from domains.app_health import scans

    def action(conn):
        pruned = scans.record_result(conn, run_id, summary, findings, truncated,
                                     clean_message(scanner_version, 100), clean_message(message),
                                     output=output)
        return pruned, scans.get_run(conn, run_id)
    try:
        return _on_users_run(plugin, run_id, action)
    except KeyError:
        return None


def _encode_cursor(key: tuple) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(key)).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple:
    padded = cursor + "=" * (-len(cursor) % 4)
    key = json.loads(base64.urlsafe_b64decode(padded.encode()))
    if not (isinstance(key, list) and len(key) == 3 and all(isinstance(k, str) for k in key)):
        raise ValueError("bad cursor")
    return tuple(key)


def list_schedules(plugin, limit: int, cursor: Optional[str]) -> dict:
    """Every schedule that isn't Off, for this plugin's scanners only, paged."""
    from domains.app_health import service
    after = _decode_cursor(cursor) if cursor else ("", "", "")
    schedules, last = service.list_schedules(plugin.name, limit, after)
    return {"schedules": schedules, "next_cursor": _encode_cursor(last) if last else None}


def parse_findings(raw_findings) -> list:
    """Already validated by the route's model; normalise optional fields."""
    out = []
    for f in raw_findings:
        reference = f.reference_url if f.reference_url and f.reference_url.startswith("https://") else None
        out.append({"severity": f.severity, "title": clean_message(f.title, 200),
                    "location": clean_message(f.location, 500), "rule_id": clean_message(f.rule_id, 100),
                    "fix": _clean_text(f.fix, 1000), "reference_url": reference})
    return out
