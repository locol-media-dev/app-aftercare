"""Per-user scanner settings, scan runs and findings (CORE-57, CORE-58).

Everything in this module reads and writes the *current user's* database, on a
connection the caller opens (apps._connect() or plugins/app_scanner.py, which pins the
user when a plugin reports on a run). Nothing here talks to a plugin.

Tables (per user):
- app_scanner_settings: one row per (app, scanner) the user ticked or once ticked:
  options, Run now when I save, schedule.
- scan_runs: one row per run. `target` is never stored: it's built from the saved
  App survey when the run is created (apps.build_target) and sent to the plugin.
- scan_findings: a run's findings, worst first, each with a fingerprint.

Fingerprints (CORE-58). sha256(scanner | rule_id | normalised location), first 16 hex.
Normalised means: lower-cased, backslashes as slashes, a URL without its query or
fragment, and a file location without its line (and column) number, because lines
move when code is edited. Two findings in one run with the same fingerprint become
one, with "(n places)" added to its location. That's what lets "🆕 New" (and later
MCP's compare, CORE-59) recognise a finding across runs.

Stuck runs. A run still queued or running two hours after it was created is marked
failed, "No word from the scanner", when it's read. Core has no timer (CLAUDE.md §3).

Retention. When a run finishes, only the newest RETAINED_RUNS runs per (app, scanner)
are kept. Their run ids are returned so the shared run index can be pruned too.

Progress and output (CORE-62). A plugin may report `running` again with a `step` label,
a `progress` percentage and its scanner's `output`. Each new label starts a timeline
entry (scan_run_steps, the last MAX_STEPS kept); the output replaces the stored copy
(scan_run_output, cleaned and masked by scan_output.py). `news_at` is when the plugin
last said anything, so a run with nothing for QUIET_AFTER_SECONDS reads as `quiet`, a
note for the user, never a state change. A run's reading (CORE-63) lives in
scan_run_explanations. All three go with the run.
"""

import hashlib
import json
import re
import time
from typing import Dict, Iterable, List, Optional
from urllib.parse import urlsplit, urlunsplit

RETAINED_RUNS = 20
MAX_FINDINGS = 500
STUCK_AFTER_SECONDS = 2 * 3600

SEVERITIES = ("critical", "high", "medium", "low", "info")
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}

QUEUED, RUNNING, SUCCEEDED, FAILED, SKIPPED, CANCELLED, REFUSED = (
    "queued", "running", "succeeded", "failed", "skipped", "cancelled", "refused")
ACTIVE = (QUEUED, RUNNING)
FINISHED = (SUCCEEDED, FAILED, SKIPPED, CANCELLED, REFUSED)
# What a plugin may move a run to with a status report (succeeded comes with a result).
REPORTABLE = (RUNNING, SKIPPED, FAILED, CANCELLED)

STUCK_MESSAGE = "No word from the scanner."

# CORE-62
QUIET_AFTER_SECONDS = 5 * 60   # "No news from the scanner for 5 minutes" (shown, not acted on)
MAX_STEPS = 20                 # timeline entries kept per run
STEP_LIMIT = 120               # characters in a step label

_LINE_SUFFIX = re.compile(r"(:\d+)+$")


def ensure_tables(cursor) -> None:
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS app_scanner_settings (
            app_id TEXT NOT NULL,
            scanner TEXT NOT NULL,
            enabled INTEGER NOT NULL,
            options_json TEXT NOT NULL,
            run_now INTEGER NOT NULL,
            schedule_json TEXT NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (app_id, scanner)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS scan_runs (
            id TEXT PRIMARY KEY,
            app_id TEXT NOT NULL,
            scanner TEXT NOT NULL,
            trigger TEXT NOT NULL,
            status TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            summary_json TEXT,
            truncated INTEGER NOT NULL DEFAULT 0,
            scanner_version TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            started_at REAL,
            finished_at REAL
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS scan_runs_by_app
        ON scan_runs (app_id, scanner, created_at)
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS scan_findings (
            run_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            fingerprint TEXT NOT NULL,
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            location TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            fix TEXT NOT NULL,
            reference_url TEXT,
            PRIMARY KEY (run_id, seq),
            UNIQUE (run_id, fingerprint)
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS scan_findings_by_fingerprint
        ON scan_findings (fingerprint)
    """)
    # CORE-62: the step a running scan is on, its progress, and when the plugin last said
    # anything (for the "no news for 5 minutes" note). Added to existing tables in place.
    _add_column(cursor, "scan_runs", "step", "TEXT NOT NULL DEFAULT ''")
    _add_column(cursor, "scan_runs", "progress", "INTEGER")
    _add_column(cursor, "scan_runs", "step_at", "REAL")
    _add_column(cursor, "scan_runs", "news_at", "REAL")
    # CORE-71: the options a run was started with, so What happened can say when two runs
    # it compares used different settings. NULL on runs made before this column existed.
    _add_column(cursor, "scan_runs", "options_json", "TEXT")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS scan_run_steps (
            run_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            label TEXT NOT NULL,
            started_at REAL NOT NULL,
            PRIMARY KEY (run_id, seq)
        )
    """)
    # Separate from scan_runs so the results page doesn't read 64 KB per run.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS scan_run_output (
            run_id TEXT PRIMARY KEY,
            text TEXT NOT NULL,
            cut INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL
        )
    """)
    # CORE-63: the plain-words reading of a finished run, made the first time it's opened.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS scan_run_explanations (
            run_id TEXT PRIMARY KEY,
            text TEXT NOT NULL,
            llm_label TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        )
    """)


_MIGRATED_TABLES = {"scan_runs"}


def _add_column(cursor, table: str, column: str, ddl: str) -> None:
    """ALTER TABLE … ADD COLUMN, once. DDL can't take bound parameters, so the table is
    checked against a fixed set and every caller passes literals from this file."""
    if table not in _MIGRATED_TABLES or not re.fullmatch(r"[a-z_]+", column):
        raise ValueError(f"not a migratable column: {table}.{column}")
    existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


# ---- settings ---------------------------------------------------------------

def get_settings(conn, app_id: str) -> List[dict]:
    rows = conn.execute(
        "SELECT scanner, enabled, options_json, run_now, schedule_json, updated_at "
        "FROM app_scanner_settings WHERE app_id = ? ORDER BY scanner", (app_id,)).fetchall()
    return [{"scanner": r[0], "enabled": bool(r[1]), "options": json.loads(r[2]),
             "run_now": bool(r[3]), "schedule": json.loads(r[4]), "updated_at": r[5]} for r in rows]


def get_setting(conn, app_id: str, scanner: str) -> Optional[dict]:
    return next((s for s in get_settings(conn, app_id) if s["scanner"] == scanner), None)


def put_setting(conn, app_id: str, scanner: str, enabled: bool, options: dict, run_now: bool,
                schedule: dict) -> None:
    conn.execute(
        """
        INSERT INTO app_scanner_settings
            (app_id, scanner, enabled, options_json, run_now, schedule_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(app_id, scanner) DO UPDATE SET
            enabled = excluded.enabled, options_json = excluded.options_json,
            run_now = excluded.run_now, schedule_json = excluded.schedule_json,
            updated_at = excluded.updated_at
        """,
        (app_id, scanner, int(enabled), json.dumps(options), int(run_now), json.dumps(schedule), time.time()),
    )


# ---- runs -------------------------------------------------------------------

def _iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _run_row_to_dict(row, now: Optional[float] = None) -> dict:
    now = time.time() if now is None else now
    status, created, started, finished = row[4], row[9], row[10], row[11]
    news_at = row[15] or started or created
    active = status in ACTIVE
    end = finished if finished else (now if started else None)
    return {
        "id": row[0], "app_id": row[1], "scanner": row[2], "trigger": row[3], "status": status,
        "message": row[5], "summary": json.loads(row[6]) if row[6] else None,
        "truncated": bool(row[7]), "scanner_version": row[8],
        "created_at": _iso(created), "started_at": _iso(started), "finished_at": _iso(finished),
        "finished": status in FINISHED,
        # CORE-62
        "step": row[12] or "", "progress": row[13], "step_at": _iso(row[14]),
        "duration_seconds": int(end - started) if (started and end) else None,
        "quiet": active and (now - news_at) > QUIET_AFTER_SECONDS,
        # CORE-71: None for runs made before options were recorded.
        "options": json.loads(row[16]) if row[16] else None,
    }


_RUN_COLUMNS = ("id, app_id, scanner, trigger, status, message, summary_json, truncated, "
                "scanner_version, created_at, started_at, finished_at, step, progress, step_at, news_at, "
                "options_json")


def create_run(conn, run_id: str, app_id: str, scanner: str, trigger: str,
               options: Optional[dict] = None) -> None:
    conn.execute(
        "INSERT INTO scan_runs (id, app_id, scanner, trigger, status, created_at, options_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run_id, app_id, scanner, trigger, QUEUED, time.time(),
         json.dumps(options) if options is not None else None))


def expire_stuck(conn, now: Optional[float] = None) -> List[str]:
    """Mark runs with no word for STUCK_AFTER_SECONDS failed. Returns their ids.

    A command, never part of a read (L-18, APP-FR-004): reads used to call it and commit,
    so a GET changed data. It runs before a new run is created
    (app_scanner._new_run) and every few minutes from the outbox loop
    (app_scanner.expire_stuck_runs), so a stuck run still shows as failed without anyone
    starting another. The caller commits.
    """
    now = time.time() if now is None else now
    rows = conn.execute(
        f"SELECT id FROM scan_runs WHERE status IN (?, ?) AND created_at < ?",
        (QUEUED, RUNNING, now - STUCK_AFTER_SECONDS)).fetchall()
    ids = [r[0] for r in rows]
    for run_id in ids:
        conn.execute("UPDATE scan_runs SET status = ?, message = ?, finished_at = ? WHERE id = ?",
                     (FAILED, STUCK_MESSAGE, now, run_id))
    return ids


def get_run(conn, run_id: str) -> Optional[dict]:
    row = conn.execute(f"SELECT {_RUN_COLUMNS} FROM scan_runs WHERE id = ?", (run_id,)).fetchone()
    return _run_row_to_dict(row) if row else None


def list_runs(conn, app_id: str, scanner: Optional[str] = None, limit: int = RETAINED_RUNS) -> List[dict]:
    if scanner:
        rows = conn.execute(f"SELECT {_RUN_COLUMNS} FROM scan_runs WHERE app_id = ? AND scanner = ? "
                            f"ORDER BY created_at DESC LIMIT ?", (app_id, scanner, limit)).fetchall()
    else:
        rows = conn.execute(f"SELECT {_RUN_COLUMNS} FROM scan_runs WHERE app_id = ? "
                            f"ORDER BY created_at DESC LIMIT ?", (app_id, limit)).fetchall()
    return [_run_row_to_dict(r) for r in rows]


def finish_refused(conn, run_id: str, message: str) -> None:
    conn.execute("UPDATE scan_runs SET status = ?, message = ?, finished_at = ? WHERE id = ?",
                 (REFUSED, message, time.time(), run_id))


def finish_failed(conn, run_id: str, message: str) -> None:
    conn.execute("UPDATE scan_runs SET status = ?, message = ?, finished_at = ? WHERE id = ?",
                 (FAILED, message, time.time(), run_id))


class RunFinished(Exception):
    """The run already finished: a report on it is a 409."""


class InvalidTransition(Exception):
    """A status the run can't move to from where it is."""


def report_status(conn, run_id: str, status: str, message: str, step: Optional[str] = None,
                  progress: Optional[int] = None, output: Optional[str] = None) -> List[str]:
    """Move a run forward. Returns run ids pruned by retention when the run finished.

    queued -> running | skipped | failed | cancelled; running -> the same less queued.
    Reporting `running` again is how a plugin says what it's doing now (CORE-62): a new
    `step` label starts a timeline entry, `progress` (0-100) updates the bar, and
    `output` replaces the stored output. None of those move the status.
    """
    run = get_run(conn, run_id)
    if run is None:
        raise KeyError(run_id)
    if run["status"] in FINISHED:
        raise RunFinished(run_id)
    if status not in REPORTABLE:
        raise InvalidTransition(status)
    now = time.time()
    conn.execute("UPDATE scan_runs SET news_at = ? WHERE id = ?", (now, run_id))
    if output is not None:
        set_output(conn, run_id, output, now)
    if status == RUNNING:
        if run["status"] == QUEUED:
            conn.execute("UPDATE scan_runs SET status = ?, message = ?, started_at = ? WHERE id = ?",
                         (RUNNING, message, now, run_id))
        if step:
            _record_step(conn, run, step, now)
        if progress is not None:
            conn.execute("UPDATE scan_runs SET progress = ? WHERE id = ?", (max(0, min(100, int(progress))), run_id))
        return []
    conn.execute("UPDATE scan_runs SET status = ?, message = ?, finished_at = ?, progress = NULL WHERE id = ?",
                 (status, message, now, run_id))
    return prune(conn, run["app_id"], run["scanner"])


def _record_step(conn, run: dict, label: str, now: float) -> None:
    """A new step label starts a timeline entry; the same label again is no change."""
    label = label[:STEP_LIMIT]
    if label == run.get("step"):
        return
    row = conn.execute("SELECT COALESCE(MAX(seq), -1) FROM scan_run_steps WHERE run_id = ?", (run["id"],)).fetchone()
    seq = row[0] + 1
    conn.execute("INSERT INTO scan_run_steps (run_id, seq, label, started_at) VALUES (?, ?, ?, ?)",
                 (run["id"], seq, label, now))
    conn.execute("DELETE FROM scan_run_steps WHERE run_id = ? AND seq <= ?", (run["id"], seq - MAX_STEPS))
    # A new step resets the bar: progress belongs to the step that reported it.
    conn.execute("UPDATE scan_runs SET step = ?, step_at = ?, progress = NULL WHERE id = ?", (label, now, run["id"]))


def steps_for(conn, run_id: str) -> List[dict]:
    """The timeline, oldest first, each with how long it took (the last one: so far, or
    until the run finished)."""
    rows = conn.execute("SELECT label, started_at FROM scan_run_steps WHERE run_id = ? ORDER BY seq",
                        (run_id,)).fetchall()
    finished = conn.execute("SELECT finished_at FROM scan_runs WHERE id = ?", (run_id,)).fetchone()
    end_of_last = (finished[0] if finished and finished[0] else time.time())
    out = []
    for i, (label, started_at) in enumerate(rows):
        until = rows[i + 1][1] if i + 1 < len(rows) else end_of_last
        out.append({"label": label, "started_at": _iso(started_at),
                    "seconds": max(0, int(until - started_at)), "current": i + 1 == len(rows) and not (finished and finished[0])})
    return out


# ---- output (CORE-62) --------------------------------------------------------

def set_output(conn, run_id: str, raw: str, now: Optional[float] = None) -> None:
    """Replace the run's stored output with this (cleaned, masked, last 64 KB)."""
    import scan_output
    text, cut = scan_output.clean(raw)
    conn.execute(
        "INSERT INTO scan_run_output (run_id, text, cut, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(run_id) DO UPDATE SET text = excluded.text, cut = excluded.cut, updated_at = excluded.updated_at",
        (run_id, text, int(cut), time.time() if now is None else now))


def get_output(conn, run_id: str) -> Optional[dict]:
    row = conn.execute("SELECT text, cut, updated_at FROM scan_run_output WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    return {"text": row[0], "cut": bool(row[1]), "updated_at": _iso(row[2])}


def has_output(conn, run_id: str) -> bool:
    row = conn.execute("SELECT length(text) FROM scan_run_output WHERE run_id = ?", (run_id,)).fetchone()
    return bool(row and row[0])


# ---- explanations (CORE-63) ----------------------------------------------------

def get_explanation(conn, run_id: str) -> Optional[dict]:
    row = conn.execute("SELECT text, llm_label, created_at FROM scan_run_explanations WHERE run_id = ?",
                       (run_id,)).fetchone()
    if row is None:
        return None
    return {"text": row[0], "llm_label": row[1], "created_at": _iso(row[2])}


def save_explanation(conn, run_id: str, text: str, llm_label: str) -> None:
    conn.execute(
        "INSERT INTO scan_run_explanations (run_id, text, llm_label, created_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(run_id) DO UPDATE SET text = excluded.text, llm_label = excluded.llm_label, "
        "created_at = excluded.created_at",
        (run_id, text, llm_label, time.time()))


# ---- findings ---------------------------------------------------------------

def normalise_location(location: str) -> str:
    value = (location or "").strip().lower().replace("\\", "/")
    if "://" in value:
        try:
            parts = urlsplit(value)
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        except ValueError:
            return value
    return _LINE_SUFFIX.sub("", value)


def fingerprint(scanner: str, rule_id: str, location: str) -> str:
    key = f"{scanner}|{(rule_id or '').strip().lower()}|{normalise_location(location)}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _merge(scanner: str, findings: Iterable[dict]) -> List[dict]:
    """Fingerprint, merge duplicates (keeping the worst severity), sort worst first."""
    merged: Dict[str, dict] = {}
    counts: Dict[str, int] = {}
    for finding in findings:
        fp = fingerprint(scanner, finding["rule_id"], finding["location"])
        counts[fp] = counts.get(fp, 0) + 1
        current = merged.get(fp)
        if current is None:
            merged[fp] = {**finding, "fingerprint": fp}
        elif SEVERITY_RANK[finding["severity"]] < SEVERITY_RANK[current["severity"]]:
            merged[fp] = {**finding, "fingerprint": fp, "location": current["location"]}
    out = []
    for fp, finding in merged.items():
        if counts[fp] > 1:
            finding["location"] = f"{finding['location']} ({counts[fp]} places)"[:600]
        out.append(finding)
    out.sort(key=lambda f: (SEVERITY_RANK[f["severity"]], f["title"].lower()))
    return out


def record_result(conn, run_id: str, summary: dict, findings: List[dict], truncated: bool,
                  scanner_version: str, message: str = "", output: Optional[str] = None) -> List[str]:
    """Finish a run as succeeded with its findings. Returns run ids pruned by retention."""
    run = get_run(conn, run_id)
    if run is None:
        raise KeyError(run_id)
    if run["status"] in FINISHED:
        raise RunFinished(run_id)
    if output is not None:
        set_output(conn, run_id, output)
    rows = _merge(run["scanner"], findings)
    conn.execute("DELETE FROM scan_findings WHERE run_id = ?", (run_id,))
    for seq, f in enumerate(rows):
        conn.execute(
            "INSERT INTO scan_findings (run_id, seq, fingerprint, severity, title, location, rule_id, "
            "fix, reference_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, seq, f["fingerprint"], f["severity"], f["title"], f["location"], f["rule_id"],
             f["fix"], f.get("reference_url")))
    now = time.time()
    conn.execute(
        "UPDATE scan_runs SET status = ?, message = ?, summary_json = ?, truncated = ?, "
        "scanner_version = ?, started_at = COALESCE(started_at, ?), finished_at = ?, news_at = ?, "
        "progress = NULL WHERE id = ?",
        (SUCCEEDED, message, json.dumps(summary), int(truncated), scanner_version, now, now, now, run_id))
    return prune(conn, run["app_id"], run["scanner"])


def findings_for(conn, run_id: str) -> List[dict]:
    rows = conn.execute(
        "SELECT fingerprint, severity, title, location, rule_id, fix, reference_url "
        "FROM scan_findings WHERE run_id = ? ORDER BY seq", (run_id,)).fetchall()
    return [{"fingerprint": r[0], "severity": r[1], "title": r[2], "location": r[3],
             "rule_id": r[4], "fix": r[5], "reference_url": r[6]} for r in rows]


def _previous_success(conn, app_id: str, scanner: str, before: str) -> Optional[str]:
    row = conn.execute(
        "SELECT id FROM scan_runs WHERE app_id = ? AND scanner = ? AND status = ? "
        "AND created_at < (SELECT created_at FROM scan_runs WHERE id = ?) "
        "ORDER BY created_at DESC LIMIT 1", (app_id, scanner, SUCCEEDED, before)).fetchone()
    return row[0] if row else None


def run_with_findings(conn, run_id: str) -> Optional[dict]:
    """A run, its findings, and how they compare with the previous successful run.

    The baseline (`previous`) is the latest *succeeded* run of the same app and scanner
    created before this one: a failed run has no findings, so comparing with one would
    make everything look new. 🆕 and What happened (CORE-71) use the same baseline, so
    the list and the reading can't disagree.

    `comparison` is {new, still, gone} counts, only for a succeeded run with a baseline.
    `gone` lists baseline findings this run didn't report; it's left empty when this
    run was cut short (`truncated`), because a missing finding may just be past the cap.
    """
    run = get_run(conn, run_id)
    if run is None:
        return None
    findings = findings_for(conn, run_id)
    previous = _previous_success(conn, run["app_id"], run["scanner"], run_id)
    before = findings_for(conn, previous) if previous else []
    seen = {f["fingerprint"] for f in before} if previous else None
    for f in findings:
        # No earlier successful run: nothing to compare with, so nothing is "new".
        f["new"] = seen is not None and f["fingerprint"] not in seen
    baseline, comparison, gone = None, None, []
    if previous:
        prev = get_run(conn, previous)
        baseline = {key: prev[key] for key in ("id", "created_at", "finished_at", "summary", "truncated",
                                               "scanner_version", "options")}
        baseline["found"] = len(before)
        if run["status"] == SUCCEEDED:
            current = {f["fingerprint"] for f in findings}
            gone = [] if run["truncated"] else [f for f in before if f["fingerprint"] not in current]
            new = sum(1 for f in findings if f["new"])
            comparison = {"new": new, "still": len(findings) - new,
                          "gone": None if run["truncated"] else len(gone)}
    output = get_output(conn, run_id)
    return {**run, "findings": findings, "previous_run_id": previous,
            "previous": baseline, "comparison": comparison, "gone": gone,   # CORE-71
            "steps": steps_for(conn, run_id),                       # CORE-62
            "has_output": bool(output and output["text"]),
            "output_cut": bool(output and output["cut"]),
            "explanation": get_explanation(conn, run_id)}           # CORE-63


def latest_results(conn, app_id: str) -> Dict[str, dict]:
    """Per scanner: its last run (any status) and the last successful run's findings."""
    out: Dict[str, dict] = {}
    scanners = [r[0] for r in conn.execute(
        "SELECT DISTINCT scanner FROM scan_runs WHERE app_id = ?", (app_id,)).fetchall()]
    for scanner in scanners:
        last = list_runs(conn, app_id, scanner, limit=1)
        row = conn.execute("SELECT id FROM scan_runs WHERE app_id = ? AND scanner = ? AND status = ? "
                           "ORDER BY created_at DESC LIMIT 1", (app_id, scanner, SUCCEEDED)).fetchone()
        out[scanner] = {"last_run": last[0] if last else None,
                        "latest_success": run_with_findings(conn, row[0]) if row else None}
    return out


def latest_runs(conn, app_id: str) -> Dict[str, dict]:
    """Per scanner: its last run and its last successful run, without findings.

    What the board needs (CORE-64): a row's state and counts, cheaply. The run view
    loads findings, steps and output for one run when it's opened.
    """
    out: Dict[str, dict] = {}
    scanners = [r[0] for r in conn.execute(
        "SELECT DISTINCT scanner FROM scan_runs WHERE app_id = ?", (app_id,)).fetchall()]
    for scanner in scanners:
        last = list_runs(conn, app_id, scanner, limit=1)
        row = conn.execute(f"SELECT {_RUN_COLUMNS} FROM scan_runs WHERE app_id = ? AND scanner = ? AND status = ? "
                           f"ORDER BY created_at DESC LIMIT 1", (app_id, scanner, SUCCEEDED)).fetchone()
        out[scanner] = {"last_run": last[0] if last else None,
                        "latest_success": _run_row_to_dict(row) if row else None}
    return out


def app_summaries(conn) -> Dict[str, dict]:
    """Per app: worst severity among each scanner's latest successful run, and when."""
    rows = conn.execute(f"""
        SELECT r.app_id, r.id, r.finished_at, r.summary_json
        FROM scan_runs r
        WHERE r.status = ? AND r.created_at = (
            SELECT MAX(created_at) FROM scan_runs x
            WHERE x.app_id = r.app_id AND x.scanner = r.scanner AND x.status = ?)
    """, (SUCCEEDED, SUCCEEDED)).fetchall()
    out: Dict[str, dict] = {}
    for app_id, _run_id, finished_at, summary_json in rows:
        summary = json.loads(summary_json) if summary_json else {}
        worst = next((s for s in SEVERITIES if summary.get(s)), "clean")
        entry = out.setdefault(app_id, {"worst_open_severity": "clean", "last_scan_at": None})
        current = entry["worst_open_severity"]
        if current == "clean" or (worst != "clean" and SEVERITY_RANK[worst] < SEVERITY_RANK[current]):
            entry["worst_open_severity"] = worst
        if finished_at and (entry["last_scan_at"] is None or _iso(finished_at) > entry["last_scan_at"]):
            entry["last_scan_at"] = _iso(finished_at)
    return out


# ---- retention and deletion ---------------------------------------------------

def prune(conn, app_id: str, scanner: str) -> List[str]:
    """Keep the newest RETAINED_RUNS runs of (app, scanner). Returns the deleted ids."""
    rows = conn.execute("SELECT id FROM scan_runs WHERE app_id = ? AND scanner = ? "
                        "ORDER BY created_at DESC", (app_id, scanner)).fetchall()
    old = [r[0] for r in rows[RETAINED_RUNS:]]
    for run_id in old:
        _delete_run_rows(conn, run_id)
        conn.execute("DELETE FROM scan_runs WHERE id = ?", (run_id,))
    return old


def _delete_run_rows(conn, run_id: str) -> None:
    """Everything hanging off a run: CORE-58 findings, CORE-62 steps and output, CORE-63
    readings. Literal SQL, one statement per table (CLAUDE.md §4.3)."""
    conn.execute("DELETE FROM scan_findings WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM scan_run_steps WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM scan_run_output WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM scan_run_explanations WHERE run_id = ?", (run_id,))


def delete_for_app(conn, app_id: str) -> List[str]:
    """Remove an app's settings, runs and everything they hold. Returns the deleted run ids."""
    run_ids = [r[0] for r in conn.execute("SELECT id FROM scan_runs WHERE app_id = ?", (app_id,)).fetchall()]
    for run_id in run_ids:
        _delete_run_rows(conn, run_id)
    conn.execute("DELETE FROM scan_runs WHERE app_id = ?", (app_id,))
    conn.execute("DELETE FROM app_scanner_settings WHERE app_id = ?", (app_id,))
    return run_ids
