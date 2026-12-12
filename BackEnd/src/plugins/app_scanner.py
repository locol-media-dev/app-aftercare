"""App-scanner plugins: plugins that scan users' apps (CORE-57, CORE-58, contract 1.4).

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

Scans are asynchronous. Core creates the run (scans.py), asks the plugin, and the
plugin reports progress and the result later through the plugin service API
(service_api.py, which calls report_status() / report_result() here). A scheduled scan
starts on the plugin's side (it keeps the clock; core has no timer) by asking core for
a run (scheduled_run()), which answers only if that scanner is still on with a schedule
for that app, and hands back the app's *current* target.

Writes from a plugin into a user's database. A first for the plugin service API, and
kept narrow: the plugin names a run id core issued to *it*; the shared scan_run_index
says whose run it is; that user is pinned for the call (db_manager.user_context,
CORE-45), and only that run's rows change.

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
from typing import Dict, List, Optional, Tuple

from fastapi import HTTPException
import shared_db
from plain_text import clean_message
from plugins import delivery, outbox, registry
from plugins.events import (
    AppDeleted, AppScannerConfigured, AppScannerRemoved, ScanRequested, ScannerCatalogueRequested,
    ScannerFoldersRequested, ScanSchedule, ScanTarget, build_envelope,
)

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
OPTION_ANSWER_LIMIT = 1000
LIMITS = {"name": 60, "category": 40, "summary": 300, "explanation": 2000, "not_checked": 300,
          "message": 300, "question": 200, "help": 500, "option": 100}
NEEDS = ("code", "url")
QUESTION_TYPES = {"text_input": "text", "selectbox": "select", "multiselect": "multiselect"}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
REFUSAL_CODES = ("busy", "target_not_allowed", "not_ready", "invalid")

_SCANNER_ID = re.compile(r"^[a-z0-9-]{1,40}$")
_QUESTION_ID = re.compile(r"^[a-z0-9_]{1,40}$")
_FULL_ID = re.compile(r"^([a-z0-9-]{1,63})/([a-z0-9-]{1,40})$")
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

NO_ANSWER = "The scanner didn't answer. Try again later."
NOT_AVAILABLE = "No longer available."
NOT_ENABLED = "Turn this scanner on for the app and save first."
REFUSALS = {
    "busy": "The scanner queue is full. Try again in a few minutes.",
    "target_not_allowed": "The scanner can't use this app's folder or address.",
    "not_ready": "The scanner isn't ready yet.",
    "invalid": "The scanner couldn't use these settings.",
}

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


def _user_exists(user_id: str) -> bool:
    with shared_db.connection() as conn:
        return conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is not None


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


def validate_schedule(raw) -> Tuple[Optional[dict], Optional[str]]:
    """(schedule, problem). Off is {"kind": "off"}."""
    if raw is None:
        return {"kind": "off"}, None
    if not isinstance(raw, dict):
        return None, "The schedule isn't valid."
    kind = raw.get("kind", "off")
    if kind == "off":
        return {"kind": "off"}, None
    if kind not in ("daily", "weekly"):
        return None, "The schedule must be Off, Daily or Weekly."
    at = raw.get("time")
    if not isinstance(at, str) or not _TIME.match(at):
        return None, "The schedule needs a time, like 09:00."
    if kind == "daily":
        return {"kind": "daily", "time": at}, None
    day = raw.get("day")
    if day not in DAYS:
        return None, "A weekly schedule needs a day."
    return {"kind": "weekly", "time": at, "day": day}, None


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
    import apps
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
    import apps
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


# ---- options --------------------------------------------------------------------

def validate_options(questions: list, raw, use_defaults: bool = True,
                     defaults: Optional[dict] = None) -> Tuple[dict, List[str]]:
    """(clean options, problems) for a scanner's own questions. Unknown keys are dropped."""
    raw = raw if isinstance(raw, dict) else {}
    defaults = defaults or {}
    clean, problems = {}, []
    for q in questions:
        if q["only_if"]:
            wanted, actual = q["only_if"]["value"], clean.get(q["only_if"]["field"])
            if (actual not in wanted) if isinstance(wanted, list) else (actual != wanted):
                continue
        value = raw.get(q["id"], defaults.get(q["id"]) if use_defaults else None)
        if q["type"] == "multiselect":
            if value in (None, ""):
                value = []
            if not isinstance(value, list) or not all(isinstance(v, str) and v in q["options"] for v in value):
                problems.append(f"{q['question']}: choose from the list.")
                continue
            value = list(dict.fromkeys(value))
        elif q["type"] == "select":
            if value in (None, ""):
                value = q["options"][0]
            if value not in q["options"]:
                problems.append(f"{q['question']}: {str(value)[:60]!r} isn't one of the choices.")
                continue
        else:
            value = "" if value is None else value
            if not isinstance(value, str):
                problems.append(f"{q['question']}: expected text.")
                continue
            value = clean_message(value, OPTION_ANSWER_LIMIT)
        if q["required"] and value in ("", []):
            problems.append(f"{q['question']}: please answer it.")
            continue
        clean[q["id"]] = value
    return clean, problems


# ---- settings (the Scanners tab) ---------------------------------------------------

def _schedule_on(schedule: dict) -> bool:
    return bool(schedule) and schedule.get("kind") in ("daily", "weekly")


def scanner_settings(user_id: str, app_id: str) -> dict:
    """The Scanners tab: every offered scanner, with this app's saved settings, plus any
    saved setting whose scanner is no longer offered."""
    import apps
    import scans
    answers = apps.get_answers(app_id)
    if answers is None:
        raise HTTPException(status_code=404, detail=apps.NOT_FOUND)
    target = apps.build_target(answers)
    conn = apps._connect()
    try:
        saved = {s["scanner"]: s for s in scans.get_settings(conn, app_id)}
    finally:
        conn.close()
    offered = catalogue_for(user_id)
    rows = []
    for scanner in offered:
        rows.append({**scanner, "available": True,
                     "blocked": apps.has_needs(target, scanner["needs"]),
                     "setting": saved.pop(scanner["id"], None)})
    for scanner_id, setting in saved.items():
        rows.append({"id": scanner_id, "name": scanner_id, "available": False,
                     "message": NOT_AVAILABLE, "setting": setting})
    return {"timezone": install_timezone(), "scanners": rows}


def save_settings(user_id: str, app_id: str, entries) -> dict:
    """Save the Scanners tab, tell the plugins, then start every ticked Run now."""
    import apps
    import scans
    if not isinstance(entries, list):
        raise HTTPException(status_code=422, detail={"problems": ["Send a list of scanners."]})
    answers = apps.get_answers(app_id)
    if answers is None:
        raise HTTPException(status_code=404, detail=apps.NOT_FOUND)
    target = apps.build_target(answers)
    offered = {s["id"]: s for s in catalogue_for(user_id)}
    conn = apps._connect()
    try:
        saved = {s["scanner"]: s for s in scans.get_settings(conn, app_id)}
    finally:
        conn.close()

    problems, clean = [], []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("scanner"), str):
            problems.append("Each scanner needs its id.")
            continue
        scanner_id, enabled = entry["scanner"], entry.get("enabled") is True
        scanner = offered.get(scanner_id)
        if scanner is None:
            if enabled:
                problems.append(f"{scanner_id}: {NOT_AVAILABLE}")
                continue
            # A scanner that's no longer offered can still be switched off, so its
            # schedule stops (the shared row goes and its plugin, if still declared, is
            # told). Its options and schedule stay saved in case it comes back. Anything
            # else about it is left untouched: there's no catalogue to check it against.
            was, parts = saved.get(scanner_id), split_id(scanner_id)
            if was is not None and was["enabled"] and parts:
                clean.append(({"id": scanner_id, "plugin": parts[0], "scanner": parts[1], "name": scanner_id},
                              False, was["options"], False, was["schedule"]))
            continue
        options, option_problems = validate_options(scanner["questions"], entry.get("options"),
                                                    defaults=scanner["defaults"]["options"])
        schedule, schedule_problem = validate_schedule(entry.get("schedule"))
        if enabled:
            problems += [f"{scanner['name']}: {p}" for p in option_problems]
            if schedule_problem:
                problems.append(f"{scanner['name']}: {schedule_problem}")
            blocked = apps.has_needs(target, scanner["needs"])
            if blocked:
                problems.append(f"{scanner['name']}: {blocked}")
        clean.append((scanner, enabled, options, entry.get("run_now") is True,
                      schedule or {"kind": "off"}))
    if problems:
        raise HTTPException(status_code=422, detail={"problems": problems})

    conn = apps._connect()
    try:
        before = {s["scanner"]: s for s in scans.get_settings(conn, app_id)}
        for scanner, enabled, options, run_now, schedule in clean:
            scans.put_setting(conn, app_id, scanner["id"], enabled, options, run_now, schedule)
        conn.commit()
    finally:
        conn.close()

    with shared_db.connection() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        for scanner, enabled, _options, _run_now, schedule in clean:
            plugin, sid = scanner["plugin"], scanner["scanner"]
            was = before.get(scanner["id"])
            if enabled and _schedule_on(schedule):
                sconn.execute(
                    "INSERT INTO app_scanner_schedules (user_id, app_id, plugin, scanner, schedule, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, app_id, plugin, scanner) "
                    "DO UPDATE SET schedule = excluded.schedule, updated_at = excluded.updated_at",
                    (user_id, app_id, plugin, sid, json.dumps(schedule), time.time()))
            else:
                sconn.execute("DELETE FROM app_scanner_schedules WHERE user_id = ? AND app_id = ? "
                              "AND plugin = ? AND scanner = ?", (user_id, app_id, plugin, sid))
            if enabled and (was is None or not was["enabled"] or was["schedule"] != schedule):
                outbox.enqueue("app.scanner.configured",
                               AppScannerConfigured(user_id=user_id, app_id=app_id, scanner=sid,
                                                    schedule=ScanSchedule(**schedule)),
                               sconn, recipient=plugin)
            elif not enabled and was is not None and was["enabled"]:
                outbox.enqueue("app.scanner.removed",
                               AppScannerRemoved(user_id=user_id, app_id=app_id, scanner=sid),
                               sconn, recipient=plugin)

    runs = []
    for scanner, enabled, _options, run_now, _schedule in clean:
        if enabled and run_now:
            try:
                runs.append(start_run(user_id, app_id, scanner["id"]))
            except HTTPException as e:
                runs.append({"scanner": scanner["id"], "status": scans.REFUSED, "message": str(e.detail)})
    return {**scanner_settings(user_id, app_id), "runs": runs}


# ---- the app page's board (CORE-64) ----------------------------------------------------

def board(user_id: str, app_id: str) -> dict:
    """Everything the app page shows above the run view, in one call.

    - card: the app summary in plain words (apps.card), and one overall line;
    - rows: one per turned-on scanner, grouped by what it looks at and sorted so what
      needs the user comes first, each with its plain result, schedule and next run;
    - more: scanners that are off (or can't run here), for "More checks you can turn on".
    """
    import apps
    import scan_wording
    import scans
    app = apps.get_app(app_id)
    settings = scanner_settings(user_id, app_id)
    tz = settings["timezone"]
    conn = apps._connect()
    try:
        latest = scans.latest_runs(conn, app_id)
    finally:
        conn.close()

    rows, more = [], []
    for scanner in settings["scanners"]:
        setting = scanner.get("setting") or {}
        runs = latest.get(scanner["id"]) or {}
        if scanner.get("available") and setting.get("enabled"):
            schedule = setting.get("schedule") or {"kind": "off"}
            moment = scan_wording.next_run(schedule, tz)
            rows.append({
                "id": scanner["id"], "name": scanner["name"], "summary": scanner.get("summary", ""),
                "explanation": scanner.get("explanation", ""), "not_checked": scanner.get("not_checked", ""),
                "needs": scanner.get("needs", []), "group": scan_wording.group_for(scanner.get("needs")),
                "questions": scanner.get("questions", []), "options": setting.get("options") or {},
                "defaults": scanner.get("defaults") or {},
                "ready": scanner.get("ready", True), "message": scanner.get("message", ""),
                "blocked": scanner.get("blocked"),
                "schedule": schedule, "schedule_line": scan_wording.schedule_line(schedule),
                "next_run_at": moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None,
                "next_run_line": scan_wording.next_run_line(schedule, tz) if not scanner.get("blocked") else "",
                "last_run": runs.get("last_run"), "latest_success": runs.get("latest_success"),
                "result": scan_wording.result_line(runs.get("last_run"), tz),
            })
        elif scanner.get("available"):
            more.append({"id": scanner["id"], "name": scanner["name"], "summary": scanner.get("summary", ""),
                         "explanation": scanner.get("explanation", ""), "ready": scanner.get("ready", True),
                         "message": scanner.get("message", ""), "blocked": scanner.get("blocked"),
                         "group": scan_wording.group_for(scanner.get("needs")),
                         "has_results": scanner["id"] in latest})
        elif setting.get("enabled"):
            # Still on, but its plugin doesn't offer it any more (CORE-57): show it so it
            # can be switched off, which stops its schedule.
            rows.append({"id": scanner["id"], "name": scanner["name"], "summary": "", "group": "other",
                         "available": False, "message": NOT_AVAILABLE, "schedule": setting.get("schedule"),
                         "schedule_line": scan_wording.schedule_line(setting.get("schedule")),
                         "next_run_line": "", "last_run": runs.get("last_run"),
                         "latest_success": runs.get("latest_success"),
                         "result": scan_wording.result_line(runs.get("last_run"), tz)})
    rows.sort(key=scan_wording.sort_key)
    recommended = [m["id"] for m in more if m["ready"] and not m["blocked"]]
    return {
        "app": app, "timezone": tz,
        "overall": scan_wording.overall_line(rows, tz),
        "rows": rows, "more": more, "recommended": recommended,
        "groups": scan_wording.GROUP_HEADINGS,
        "active": any((r.get("result") or {}).get("state") in ("running", "waiting") for r in rows),
    }


def save_one(user_id: str, app_id: str, scanner_full_id: str, change: dict) -> dict:
    """Save one scanner's settings: 🗓 sends a schedule, ⚙️ options and/or enabled.

    Anything not in `change` keeps its saved value (or the plugin's default for a
    scanner never set up). Validation and plugin events are save_settings' own, so a
    per-row save and the bulk save can't disagree.
    """
    import apps
    import scans
    if not isinstance(change, dict):
        raise HTTPException(status_code=422, detail={"problems": ["Send the scanner's settings."]})
    conn = apps._connect()
    try:
        saved = scans.get_setting(conn, app_id, scanner_full_id)
    finally:
        conn.close()
    scanner = find_scanner(user_id, scanner_full_id)
    defaults = (scanner or {}).get("defaults") or {}
    entry = {
        "scanner": scanner_full_id,
        "enabled": change["enabled"] is True if "enabled" in change else bool(saved and saved["enabled"]),
        "options": change["options"] if "options" in change else
        ((saved or {}).get("options") or defaults.get("options") or {}),
        "schedule": change["schedule"] if "schedule" in change else
        ((saved or {}).get("schedule") or defaults.get("schedule") or {"kind": "off"}),
        "run_now": change.get("run_now") is True,
    }
    return save_settings(user_id, app_id, [entry])


def turn_on_recommended(user_id: str, app_id: str) -> dict:
    """✨ Turn on the recommended checks: every scanner this app can use that's off, with
    the plugin's defaults (its default schedule, and run now)."""
    state = board(user_id, app_id)
    entries = []
    for scanner_id in state["recommended"]:
        scanner = find_scanner(user_id, scanner_id)
        if scanner is None:
            continue
        defaults = scanner.get("defaults") or {}
        entries.append({"scanner": scanner_id, "enabled": True, "options": defaults.get("options") or {},
                        "schedule": defaults.get("schedule") or {"kind": "off"}, "run_now": True})
    if not entries:
        return {"runs": [], "turned_on": 0}
    result = save_settings(user_id, app_id, entries)
    return {"runs": result.get("runs", []), "turned_on": len(entries)}


def run_all(user_id: str, app_id: str) -> dict:
    """▶ Run all: start every turned-on scanner that's ready and isn't already running."""
    import apps
    import scans
    # A command, so it fails stuck runs first (L-18): the board is a pure read now, and a
    # run that never reported must not count as "already running" here.
    conn = apps._connect()
    try:
        scans.expire_stuck(conn)
        conn.commit()
    finally:
        conn.close()
    state = board(user_id, app_id)
    runs = []
    for row in state["rows"]:
        if row.get("available") is False or not row.get("ready", True) or row.get("blocked"):
            runs.append({"scanner": row["id"], "name": row["name"], "status": scans.REFUSED,
                         "message": row.get("blocked") or row.get("message") or REFUSALS["not_ready"]})
            continue
        if (row.get("last_run") or {}).get("status") in scans.ACTIVE:
            continue
        try:
            run = start_run(user_id, app_id, row["id"])
            runs.append({**run, "name": row["name"]})
        except HTTPException as e:
            runs.append({"scanner": row["id"], "name": row["name"], "status": scans.REFUSED,
                         "message": str(e.detail)})
    return {"runs": runs}


# ---- runs -----------------------------------------------------------------------

def _index_run(run_id: str, user_id: str, plugin_name: str) -> None:
    with shared_db.connection() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        sconn.execute("INSERT INTO scan_run_index (run_id, user_id, plugin, created_at) VALUES (?, ?, ?, ?)",
                      (run_id, user_id, plugin_name, time.time()))


def _unindex(run_ids) -> None:
    if not run_ids:
        return
    with shared_db.connection() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        sconn.executemany("DELETE FROM scan_run_index WHERE run_id = ?", [(r,) for r in run_ids])


def _new_run(user_id: str, app_id: str, scanner_full_id: str, trigger: str,
             options: Optional[dict] = None) -> str:
    """Index first, then the per-user row: an index row with no run is a harmless 404."""
    import apps
    import scans
    run_id = str(uuid.uuid4())
    _index_run(run_id, user_id, split_id(scanner_full_id)[0])
    conn = apps._connect()
    try:
        # Stuck-run expiry is a command, not part of a read (L-18): a run that never
        # reported is failed here, before the new one starts, as well as by
        # expire_stuck_runs() in the background.
        scans.expire_stuck(conn)
        scans.create_run(conn, run_id, app_id, scanner_full_id, trigger, options)
        conn.commit()
    finally:
        conn.close()
    return run_id


EXPIRE_EVERY_SECONDS = 300


def expire_stuck_runs() -> int:
    """Fail runs that never reported, for every user who could have one. Returns the count.

    Run every EXPIRE_EVERY_SECONDS by the outbox loop (outbox.register_periodic below),
    so reads can stay pure (L-18, APP-FR-004) and a stuck run still turns into "failed"
    within minutes of its limit, without the user starting another run. Only users with
    a run older than the limit in the shared index are opened, each pinned to its own
    database. One user's failure is logged and doesn't stop the others. In memory and
    single replica, like the loop that calls it (CLAUDE.md §4.8).
    """
    import apps
    import db_manager
    import scans
    with shared_db.connection() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        users = [r[0] for r in sconn.execute(
            "SELECT DISTINCT user_id FROM scan_run_index WHERE created_at < ?",
            (time.time() - scans.STUCK_AFTER_SECONDS,)).fetchall()]
    expired = 0
    for user_id in users:
        if not _user_exists(user_id):
            continue
        try:
            with db_manager.user_context(user_id, pinned=True):
                conn = apps._connect()
                try:
                    expired += len(scans.expire_stuck(conn))
                    conn.commit()
                finally:
                    conn.close()
        except Exception as e:
            print(f"[ERROR] [PLUGINS] stuck-run expiry failed for one user: {type(e).__name__}")
    return expired


outbox.register_periodic("scan-run expiry", EXPIRE_EVERY_SECONDS, expire_stuck_runs)


def _finish_now(run_id: str, status: str, message: str) -> dict:
    import apps
    import scans
    conn = apps._connect()
    try:
        if status == scans.REFUSED:
            scans.finish_refused(conn, run_id, message)
        else:
            scans.finish_failed(conn, run_id, message)
        run = scans.get_run(conn, run_id)
        conn.commit()
    finally:
        conn.close()
    return run


def start_run(user_id: str, app_id: str, scanner_full_id: str) -> dict:
    """▶ Run now (CORE-58): create the run, ask the plugin, record its answer."""
    import apps
    import scans
    answers = apps.get_answers(app_id)
    if answers is None:
        raise HTTPException(status_code=404, detail=apps.NOT_FOUND)
    conn = apps._connect()
    try:
        setting = scans.get_setting(conn, app_id, scanner_full_id)
    finally:
        conn.close()
    if setting is None or not setting["enabled"]:
        raise HTTPException(status_code=409, detail=NOT_ENABLED)
    scanner = find_scanner(user_id, scanner_full_id)
    if scanner is None:
        raise HTTPException(status_code=409, detail=NOT_AVAILABLE)
    if not scanner["ready"]:
        raise HTTPException(status_code=409, detail=scanner["message"] or REFUSALS["not_ready"])
    target = apps.build_target(answers)
    blocked = apps.has_needs(target, scanner["needs"])
    if blocked:
        raise HTTPException(status_code=409, detail=blocked)

    plugin = registry.get_plugin(scanner["plugin"])
    run_id = _new_run(user_id, app_id, scanner_full_id, "manual", setting["options"])
    request = ScanRequested(run_id=run_id, user_id=user_id, app_id=app_id, scanner=scanner["scanner"],
                            target=ScanTarget(**target), options=setting["options"])
    answer = _call(plugin, SCAN_CALL, request, SCAN_TIMEOUT_SECONDS, SCAN_MAX_BYTES) if plugin else None
    if answer is None:
        return _finish_now(run_id, scans.FAILED, NO_ANSWER)
    if answer.get("accepted") is True:
        conn = apps._connect()
        try:
            return scans.get_run(conn, run_id)
        finally:
            conn.close()
    code = answer.get("code") if answer.get("code") in REFUSAL_CODES else "invalid"
    message = clean_message(answer.get("message")) or REFUSALS[code]
    return _finish_now(run_id, scans.REFUSED, message)


# ---- the plugin's side (service_api.py) ----------------------------------------------

def scheduled_run(plugin, user_id: str, app_id: str, scanner_id: str) -> Optional[dict]:
    """A run for a due schedule: {run_id, target, options}, or None (not_scheduled)."""
    import apps
    import db_manager
    import scans
    with shared_db.connection() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        row = sconn.execute("SELECT 1 FROM app_scanner_schedules WHERE user_id = ? AND app_id = ? "
                            "AND plugin = ? AND scanner = ?",
                            (user_id, app_id, plugin.name, scanner_id)).fetchone()
    if row is None or not _user_exists(user_id):
        return None
    scanner_full_id = full_id(plugin.name, scanner_id)
    with db_manager.user_context(user_id, pinned=True):
        answers = apps.get_answers(app_id)
        if answers is None:
            return None
        conn = apps._connect()
        try:
            setting = scans.get_setting(conn, app_id, scanner_full_id)
        finally:
            conn.close()
        if setting is None or not setting["enabled"] or not _schedule_on(setting["schedule"]):
            return None
        run_id = _new_run(user_id, app_id, scanner_full_id, "schedule", setting["options"])
        target = ScanTarget(**apps.build_target(answers)).model_dump(mode="json")
    return {"run_id": run_id, "target": target, "options": setting["options"]}


def _run_owner(plugin, run_id: str) -> Optional[str]:
    with shared_db.connection() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        row = sconn.execute("SELECT user_id, plugin FROM scan_run_index WHERE run_id = ?", (run_id,)).fetchone()
    if row is None or row[1] != plugin.name:
        return None
    return row[0]


def _on_users_run(plugin, run_id: str, action):
    """Run `action(conn)` on the run's owner's database, pinned to that user.

    None when the run isn't this plugin's (or doesn't exist). Prunes the shared index for
    any runs retention removed.
    """
    import apps
    import db_manager
    user_id = _run_owner(plugin, run_id)
    if user_id is None or not _user_exists(user_id):
        return None
    with db_manager.user_context(user_id, pinned=True):
        conn = apps._connect()
        try:
            pruned, run = action(conn)
            conn.commit()
        finally:
            conn.close()
    _unindex(pruned)
    return run


def report_status(plugin, run_id: str, status: str, message: str, step: Optional[str] = None,
                  progress: Optional[int] = None, output: Optional[str] = None) -> Optional[dict]:
    import scans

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
    import scans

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
    after = _decode_cursor(cursor) if cursor else ("", "", "")
    with shared_db.connection() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        rows = sconn.execute(
            "SELECT user_id, app_id, scanner, schedule FROM app_scanner_schedules WHERE plugin = ? "
            "AND (user_id, app_id, scanner) > (?, ?, ?) ORDER BY user_id, app_id, scanner LIMIT ?",
            (plugin.name, *after, limit + 1)).fetchall()
    page = rows[:limit]
    schedules = [{"user_id": r[0], "app_id": r[1], "scanner": r[2], "schedule": json.loads(r[3])} for r in page]
    next_cursor = _encode_cursor(tuple(page[-1][:3])) if len(rows) > limit else None
    return {"schedules": schedules, "next_cursor": next_cursor}


def forget_app(user_id: str, app_id: str, run_ids: List[str]) -> None:
    """After an app is deleted: drop its shared rows and tell every scanner plugin."""
    with shared_db.connection() as sconn:
        shared_db.create_app_scanner_tables(sconn)
        sconn.execute("DELETE FROM app_scanner_schedules WHERE user_id = ? AND app_id = ?", (user_id, app_id))
        sconn.executemany("DELETE FROM scan_run_index WHERE run_id = ?", [(r,) for r in run_ids])
        for plugin in registry.get_app_scanners():
            outbox.enqueue("app.deleted", AppDeleted(user_id=user_id, app_id=app_id), sconn,
                           recipient=plugin.name)


def parse_findings(raw_findings) -> list:
    """Already validated by the route's model; normalise optional fields."""
    out = []
    for f in raw_findings:
        reference = f.reference_url if f.reference_url and f.reference_url.startswith("https://") else None
        out.append({"severity": f.severity, "title": clean_message(f.title, 200),
                    "location": clean_message(f.location, 500), "rule_id": clean_message(f.rule_id, 100),
                    "fix": _clean_text(f.fix, 1000), "reference_url": reference})
    return out
