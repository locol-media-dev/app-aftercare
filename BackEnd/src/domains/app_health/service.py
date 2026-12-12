"""D4 app_health service: an app's scanner settings, its board, and its scan runs (04a §2.7).

Moved here from plugins/app_scanner.py in step 7 (L-19): option and schedule
validation (model.py), readiness ("needs", apps.has_needs), the board, run start,
✨ recommended and ▶ run all. What a scanner is, and asking it to scan, stay in the
plugin adapter: this module reaches plugins only through scanners.catalogue_for(),
find_scanner(), request_scan() and browse_folders(), and through the outbox events it
queues (app.scanner.configured, app.scanner.removed, app.deleted).

Reads are pure (L-18): stuck-run expiry is a command, run at the start of every
run-creating command and every EXPIRE_EVERY_SECONDS from the outbox loop.

Runs are reached through their app (`/api/v2/apps/{app}/runs/{run}`): get_run() and
the other run reads answer 404 for a run that isn't that app's, as well as for another
user's (each user's runs are in their own file).
"""
import time
import uuid
from typing import List, Optional

from fastapi import HTTPException

import db_manager
from domains.app_health import apps, repository, scan_wording, scans
from domains.app_health.model import (
    NO_ANSWER, NOT_AVAILABLE, NOT_ENABLED, REFUSAL_CODES, REFUSALS, schedule_on, validate_options,
    validate_schedule,
)
from plain_text import clean_message
from plugins import app_scanner as scanners
from plugins import outbox
from plugins.events import AppDeleted, AppScannerConfigured, AppScannerRemoved, ScanRequested, ScanSchedule, ScanTarget

RUN_NOT_FOUND = "Run not found."


def scanner_settings(user_id: str, app_id: str) -> dict:
    """The Scanners tab: every offered scanner, with this app's saved settings, plus any
    saved setting whose scanner is no longer offered."""
    answers = apps.get_answers(app_id)
    if answers is None:
        raise HTTPException(status_code=404, detail=apps.NOT_FOUND)
    target = apps.build_target(answers)
    conn = repository.connect()
    try:
        saved = {s["scanner"]: s for s in scans.get_settings(conn, app_id)}
    finally:
        conn.close()
    offered = scanners.catalogue_for(user_id)
    rows = []
    for scanner in offered:
        rows.append({**scanner, "available": True,
                     "blocked": apps.has_needs(target, scanner["needs"]),
                     "setting": saved.pop(scanner["id"], None)})
    for scanner_id, setting in saved.items():
        rows.append({"id": scanner_id, "name": scanner_id, "available": False,
                     "message": NOT_AVAILABLE, "setting": setting})
    return {"timezone": scanners.install_timezone(), "scanners": rows}


def save_settings(user_id: str, app_id: str, entries) -> dict:
    """Save the Scanners tab, tell the plugins, then start every ticked Run now."""
    if not isinstance(entries, list):
        raise HTTPException(status_code=422, detail={"problems": ["Send a list of scanners."]})
    answers = apps.get_answers(app_id)
    if answers is None:
        raise HTTPException(status_code=404, detail=apps.NOT_FOUND)
    target = apps.build_target(answers)
    offered = {s["id"]: s for s in scanners.catalogue_for(user_id)}
    conn = repository.connect()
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
            was, parts = saved.get(scanner_id), scanners.split_id(scanner_id)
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

    conn = repository.connect()
    try:
        before = {s["scanner"]: s for s in scans.get_settings(conn, app_id)}
        for scanner, enabled, options, run_now, schedule in clean:
            scans.put_setting(conn, app_id, scanner["id"], enabled, options, run_now, schedule)
        conn.commit()
    finally:
        conn.close()

    with repository.shared_transaction() as sconn:
        for scanner, enabled, _options, _run_now, schedule in clean:
            plugin, sid = scanner["plugin"], scanner["scanner"]
            was = before.get(scanner["id"])
            if enabled and schedule_on(schedule):
                repository.put_schedule(sconn, user_id, app_id, plugin, sid, schedule)
            else:
                repository.drop_schedule(sconn, user_id, app_id, plugin, sid)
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
    app = apps.get_app(app_id)
    settings = scanner_settings(user_id, app_id)
    tz = settings["timezone"]
    conn = repository.connect()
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
    if not isinstance(change, dict):
        raise HTTPException(status_code=422, detail={"problems": ["Send the scanner's settings."]})
    conn = repository.connect()
    try:
        saved = scans.get_setting(conn, app_id, scanner_full_id)
    finally:
        conn.close()
    scanner = scanners.find_scanner(user_id, scanner_full_id)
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
        scanner = scanners.find_scanner(user_id, scanner_id)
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
    # A command, so it fails stuck runs first (L-18): the board is a pure read now, and a
    # run that never reported must not count as "already running" here.
    conn = repository.connect()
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

def _new_run(user_id: str, app_id: str, scanner_full_id: str, trigger: str,
             options: Optional[dict] = None) -> str:
    """Index first, then the per-user row: an index row with no run is a harmless 404."""
    run_id = str(uuid.uuid4())
    repository.index_run(run_id, user_id, scanners.split_id(scanner_full_id)[0])
    conn = repository.connect()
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
    users = repository.users_with_runs_before(time.time() - scans.STUCK_AFTER_SECONDS)
    expired = 0
    for user_id in users:
        if not repository.user_exists(user_id):
            continue
        try:
            with db_manager.user_context(user_id, pinned=True):
                conn = repository.connect()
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
    conn = repository.connect()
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
    answers = apps.get_answers(app_id)
    if answers is None:
        raise HTTPException(status_code=404, detail=apps.NOT_FOUND)
    conn = repository.connect()
    try:
        setting = scans.get_setting(conn, app_id, scanner_full_id)
    finally:
        conn.close()
    if setting is None or not setting["enabled"]:
        raise HTTPException(status_code=409, detail=NOT_ENABLED)
    scanner = scanners.find_scanner(user_id, scanner_full_id)
    if scanner is None:
        raise HTTPException(status_code=409, detail=NOT_AVAILABLE)
    if not scanner["ready"]:
        raise HTTPException(status_code=409, detail=scanner["message"] or REFUSALS["not_ready"])
    target = apps.build_target(answers)
    blocked = apps.has_needs(target, scanner["needs"])
    if blocked:
        raise HTTPException(status_code=409, detail=blocked)

    run_id = _new_run(user_id, app_id, scanner_full_id, "manual", setting["options"])
    request = ScanRequested(run_id=run_id, user_id=user_id, app_id=app_id, scanner=scanner["scanner"],
                            target=ScanTarget(**target), options=setting["options"])
    answer = scanners.request_scan(scanner["plugin"], request)
    if answer is None:
        return _finish_now(run_id, scans.FAILED, NO_ANSWER)
    if answer.get("accepted") is True:
        conn = repository.connect()
        try:
            return scans.get_run(conn, run_id)
        finally:
            conn.close()
    code = answer.get("code") if answer.get("code") in REFUSAL_CODES else "invalid"
    message = clean_message(answer.get("message")) or REFUSALS[code]
    return _finish_now(run_id, scans.REFUSED, message)


def scheduled_run(plugin_name: str, user_id: str, app_id: str, scanner_id: str) -> Optional[dict]:
    """A run for a due schedule: {run_id, target, options}, or None (not_scheduled)."""
    if not repository.has_schedule(user_id, app_id, plugin_name, scanner_id) or not repository.user_exists(user_id):
        return None
    scanner_full_id = scanners.full_id(plugin_name, scanner_id)
    with db_manager.user_context(user_id, pinned=True):
        answers = apps.get_answers(app_id)
        if answers is None:
            return None
        conn = repository.connect()
        try:
            setting = scans.get_setting(conn, app_id, scanner_full_id)
        finally:
            conn.close()
        if setting is None or not setting["enabled"] or not schedule_on(setting["schedule"]):
            return None
        run_id = _new_run(user_id, app_id, scanner_full_id, "schedule", setting["options"])
        target = ScanTarget(**apps.build_target(answers)).model_dump(mode="json")
    return {"run_id": run_id, "target": target, "options": setting["options"]}


def forget_app(user_id: str, app_id: str, run_ids: List[str]) -> None:
    """After an app is deleted: drop its shared rows and tell every scanner plugin."""
    with repository.shared_transaction() as sconn:
        repository.forget_app_rows(sconn, user_id, app_id, run_ids)
        for plugin_name in scanners.plugin_names():
            outbox.enqueue("app.deleted", AppDeleted(user_id=user_id, app_id=app_id), sconn,
                           recipient=plugin_name)


# ---- the plugin's reports (via plugins/app_scanner.py) ------------------------------

def on_users_run(plugin_name: str, run_id: str, action):
    """Run `action(conn)` on the run's owner's database, pinned to that user.

    None when the run isn't this plugin's (or doesn't exist). `action` returns
    (pruned run ids, result); the shared index is pruned for runs retention removed.
    """
    user_id = repository.run_owner(run_id, plugin_name)
    if user_id is None or not repository.user_exists(user_id):
        return None
    with db_manager.user_context(user_id, pinned=True):
        conn = repository.connect()
        try:
            pruned, run = action(conn)
            conn.commit()
        finally:
            conn.close()
    repository.unindex(pruned)
    return run


def list_schedules(plugin_name: str, limit: int, after: tuple) -> tuple:
    """(page of schedules, last key or None when there are no more) for one plugin."""
    import json
    rows = repository.schedules_page(plugin_name, after, limit)
    page = rows[:limit]
    schedules = [{"user_id": r[0], "app_id": r[1], "scanner": r[2], "schedule": json.loads(r[3])} for r in page]
    return schedules, (tuple(page[-1][:3]) if len(rows) > limit else None)


# ---- pure reads (the routes, L-13) ---------------------------------------------------

def catalogue(user_id: str) -> dict:
    return {"timezone": scanners.install_timezone(), "scanners": scanners.catalogue_for(user_id)}


def results(app_id: str) -> dict:
    """Per scanner: the last run and the last successful run's findings (🆕 marked)."""
    apps.get_app(app_id)  # 404 for an app that isn't this user's
    conn = repository.connect()
    try:
        return {"scanners": scans.latest_results(conn, app_id)}
    finally:
        conn.close()


def list_runs(app_id: str, scanner: Optional[str] = None) -> dict:
    apps.get_app(app_id)
    conn = repository.connect()
    try:
        return {"runs": scans.list_runs(conn, app_id, scanner)}
    finally:
        conn.close()


def _app_run(conn, app_id: str, run_id: str) -> dict:
    run = scans.get_run(conn, run_id)
    if run is None or run.get("app_id") != app_id:
        raise HTTPException(status_code=404, detail=RUN_NOT_FOUND)
    return run


def require_run(app_id: str, run_id: str) -> dict:
    """The run, if it is this app's (and so this user's); 404 otherwise."""
    conn = repository.connect()
    try:
        return _app_run(conn, app_id, run_id)
    finally:
        conn.close()


def get_run(user_id: str, app_id: str, run_id: str) -> dict:
    """One run with its findings, timeline and saved reading. `plain_summary` is "What
    happened" without an AI model (CORE-63)."""
    conn = repository.connect()
    try:
        _app_run(conn, app_id, run_id)
        found = scans.run_with_findings(conn, run_id)
    finally:
        conn.close()
    scanner = scanners.find_scanner(user_id, found["scanner"])
    found["plain_summary"] = scan_wording.plain_summary(found, scanner)
    return found


def run_output(app_id: str, run_id: str) -> dict:
    """The scanner's own output for a run (CORE-62): cleaned, masked plain text."""
    conn = repository.connect()
    try:
        _app_run(conn, app_id, run_id)
        return scans.get_output(conn, run_id) or {"text": "", "cut": False, "updated_at": None}
    finally:
        conn.close()


def available() -> bool:
    """Whether My Apps exists at all: some app_scanner plugin is declared (CORE-56)."""
    return scanners.available()


def browse_folders(user_id: str, path: Optional[str]) -> dict:
    """📁 Browse… (CORE-70): the plugins list the folders; core can't see the disk."""
    return scanners.browse_folders(user_id, path)


def scanner_id(plugin_name: str, scanner: str) -> str:
    return scanners.full_id(plugin_name, scanner)
