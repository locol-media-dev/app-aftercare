"""Plain words for scan states (CORE-64): one place, so every screen says the same thing.

The people using My Apps aren't technical. Tool states ("queued", "refused", "exit code
1", "truncated") never reach the page's own text. This module turns a scanner's runs,
schedule and catalogue entry into short lines a non-technical reader can act on:

- result_line():  the board row's "Last result" column
- schedule_line() / next_run(): the board row's "Schedule" column (display only: the
  plugin keeps the real clock, PERS-02)
- overall_line(): the summary card's one line across every scanner
- plain_summary(): "What happened" when there's no AI model, or it failed (CORE-63),
  with what changed since the previous successful run (comparison_line, CORE-71)
- history_label(): one line per run in "Earlier runs"

Severities are grouped the same way everywhere: **serious** (critical and high),
**worth fixing** (medium) and **minor** (low and info). The detailed five-level counts
stay in the data for anyone who wants them.

Everything interpolated here that came from a plugin (step labels, messages, scanner
names) is untrusted text. These functions return plain strings; Web escapes them at
render like every other plugin text (§4.6).

Core names no scanner here or anywhere (tests/test_no_scanner_names.py).
"""

from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Optional

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - Python < 3.9
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception

# ---- severity words ------------------------------------------------------------

GROUPS = (
    ("serious", ("critical", "high"), "🔴", "serious"),
    ("worth_fixing", ("medium",), "🟠", "worth fixing"),
    ("minor", ("low", "info"), "🔵", "minor"),
)
GROUP_TITLES = {"serious": "Serious", "worth_fixing": "Worth fixing", "minor": "Minor"}
SEVERITY_GROUP = {sev: key for key, sevs, _badge, _word in GROUPS for sev in sevs}

# Board row states, in the order rows are sorted within a group: what needs the user
# first, then what's moving, then what's fine, then what never ran.
STATE_ORDER = ("failed", "serious", "worth_fixing", "minor", "running", "waiting", "skipped",
               "clean", "never")
DAY_NAMES = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
_WEEKDAY = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

QUIET_NOTE = ("No news from the scanner for 5 minutes. Some checks are slow; "
              "it stops on its own at the scanner's time limit.")


def grouped_counts(summary: Optional[dict]) -> dict:
    """{serious, worth_fixing, minor} from a five-level summary."""
    summary = summary or {}
    return {key: sum(int(summary.get(s) or 0) for s in sevs) for key, sevs, _b, _w in GROUPS}


def counts_phrase(summary: Optional[dict]) -> str:
    """"🔴 2 serious · 🟠 1 worth fixing", or "" when there's nothing."""
    counts = grouped_counts(summary)
    return " · ".join(f"{badge} {counts[key]} {word}" for key, _s, badge, word in GROUPS if counts[key])


def worst_group(summary: Optional[dict]) -> Optional[str]:
    counts = grouped_counts(summary)
    return next((key for key, _s, _b, _w in GROUPS if counts[key]), None)


# ---- time words -----------------------------------------------------------------

def zone(tz_name: str):
    if ZoneInfo is None:
        return timezone.utc
    try:
        return ZoneInfo(tz_name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _parse_iso(iso: Optional[str]) -> Optional[datetime]:
    if not iso:
        return None
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def when(iso: Optional[str], tz_name: str = "UTC", now: Optional[datetime] = None) -> str:
    """"today 09:02", "yesterday 14:10", "Mon 09:00" (this week), "12 Nov" (older)."""
    moment = _parse_iso(iso)
    if moment is None:
        return ""
    tz = zone(tz_name)
    local = moment.astimezone(tz)
    today = (now or datetime.now(timezone.utc)).astimezone(tz).date()
    days = (today - local.date()).days
    clock = local.strftime("%H:%M")
    if days <= 0:
        return f"today {clock}"
    if days == 1:
        return f"yesterday {clock}"
    if days < 7:
        return f"{local.strftime('%a')} {clock}"
    return local.strftime("%d %b").lstrip("0")


def day_word(iso: Optional[str], tz_name: str = "UTC", now: Optional[datetime] = None) -> str:
    """"today", "yesterday", "Monday", "12 Nov": for "last checked …"."""
    moment = _parse_iso(iso)
    if moment is None:
        return ""
    tz = zone(tz_name)
    local = moment.astimezone(tz)
    days = ((now or datetime.now(timezone.utc)).astimezone(tz).date() - local.date()).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 7:
        return local.strftime("%A")
    return local.strftime("%d %b").lstrip("0")


def duration(seconds: Optional[int]) -> str:
    """"45 s", "2 min 10 s", "1 h 5 min"."""
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {secs} s" if secs and minutes < 10 else f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


# ---- schedules --------------------------------------------------------------------

def schedule_line(schedule: Optional[dict]) -> str:
    schedule = schedule or {}
    kind = schedule.get("kind")
    if kind == "daily":
        return f"Daily · {schedule.get('time', '')}"
    if kind == "weekly":
        return f"Weekly · {DAY_NAMES.get(schedule.get('day'), '?')} {schedule.get('time', '')}"
    return "Not scheduled"


def next_run(schedule: Optional[dict], tz_name: str = "UTC", now: Optional[datetime] = None) -> Optional[datetime]:
    """When this schedule next fires, as an aware UTC datetime. For display only."""
    schedule = schedule or {}
    kind = schedule.get("kind")
    if kind not in ("daily", "weekly"):
        return None
    try:
        hour, minute = (int(p) for p in str(schedule.get("time", "")).split(":"))
    except ValueError:
        return None
    tz = zone(tz_name)
    local_now = (now or datetime.now(timezone.utc)).astimezone(tz)
    for days_ahead in range(0, 8):
        day = local_now.date() + timedelta(days=days_ahead)
        if kind == "weekly" and _WEEKDAY[day.weekday()] != schedule.get("day"):
            continue
        # Built from the wall-clock time in the zone, so a DST change keeps "09:00" at 09:00.
        candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
        if candidate > local_now:
            return candidate.astimezone(timezone.utc)
    return None


def next_run_line(schedule: Optional[dict], tz_name: str = "UTC", now: Optional[datetime] = None) -> str:
    moment = next_run(schedule, tz_name, now)
    return f"next: {_future_when(moment, tz_name, now)}" if moment else ""


def _future_when(moment: datetime, tz_name: str, now: Optional[datetime]) -> str:
    tz = zone(tz_name)
    local = moment.astimezone(tz)
    days = (local.date() - (now or datetime.now(timezone.utc)).astimezone(tz).date()).days
    clock = local.strftime("%H:%M")
    if days <= 0:
        return f"today {clock}"
    if days == 1:
        return f"tomorrow {clock}"
    return f"{local.strftime('%a')} {clock}"


# ---- the board row ------------------------------------------------------------------

def result_line(last_run: Optional[dict], tz_name: str = "UTC", now: Optional[datetime] = None) -> dict:
    """{state, line, hover, note} for a scanner's latest run (any status).

    `line` is short enough for one board cell. `hover` holds the longer plain message.
    `note` is the scanner's own coverage note on a clean result ("Checked 1 lockfile …").
    """
    if not last_run:
        return {"state": "never", "line": "Not run yet", "hover": "", "note": ""}
    status = last_run.get("status")
    at = when(last_run.get("finished_at") or last_run.get("created_at"), tz_name, now)
    message = (last_run.get("message") or "").strip()
    if status == "queued":
        return {"state": "waiting", "line": "⏳ Waiting to start", "hover": "", "note": ""}
    if status == "running":
        elapsed = duration(last_run.get("duration_seconds"))
        step = (last_run.get("step") or "").strip()
        line = "⏳ Running" + (f" {elapsed}" if elapsed else "") + (f" · {step}" if step else "")
        return {"state": "running", "line": line, "hover": QUIET_NOTE if last_run.get("quiet") else "",
                "note": "", "progress": last_run.get("progress")}
    if status == "failed":
        return {"state": "failed", "line": f"⚠️ Couldn't finish · {at}",
                "hover": message or "The check stopped before it finished.", "note": ""}
    if status == "refused":
        return {"state": "failed", "line": f"⚠️ Didn't start · {at}",
                "hover": message or "The check couldn't start.", "note": ""}
    if status == "cancelled":
        return {"state": "skipped", "line": f"⏹️ Stopped · {at}", "hover": message, "note": ""}
    if status == "skipped":
        reason = message.rstrip(".") if message else "nothing to check"
        return {"state": "skipped", "line": f"⏭️ Skipped: {reason} · {at}", "hover": message, "note": ""}
    # succeeded
    group = worst_group(last_run.get("summary"))
    if group is None:
        return {"state": "clean", "line": f"✅ No problems found · {at}", "hover": message, "note": message}
    return {"state": group, "line": f"{counts_phrase(last_run.get('summary'))} · {at}", "hover": message,
            "note": message}


def group_for(needs: Iterable[str]) -> str:
    """Which board group a scanner goes in, from what it needs (never its name)."""
    needs = list(needs or [])
    if "code" in needs:
        return "code"
    if "url" in needs:
        return "url"
    return "other"


GROUP_HEADINGS = {"code": "Checks your code", "url": "Checks your running app", "other": "Other checks"}


def sort_key(row: dict):
    state = (row.get("result") or {}).get("state", "never")
    return (STATE_ORDER.index(state) if state in STATE_ORDER else len(STATE_ORDER), (row.get("name") or "").lower())


# ---- the summary card -----------------------------------------------------------------

def overall_line(rows: List[dict], tz_name: str = "UTC", now: Optional[datetime] = None) -> str:
    """One line across every turned-on scanner, for the summary card."""
    if not rows:
        return "Not checked yet. Turn on a check below."
    results = [r.get("result") or {} for r in rows]
    failed = sum(1 for r in results if r.get("state") == "failed")
    running = sum(1 for r in results if r.get("state") in ("running", "waiting"))
    totals = {"serious": 0, "worth_fixing": 0, "minor": 0}
    checked, last = 0, None
    for row in rows:
        success = row.get("latest_success")
        if not success:
            continue
        checked += 1
        for key, value in grouped_counts(success.get("summary")).items():
            totals[key] += value
        finished = success.get("finished_at")
        if finished and (last is None or finished > last):
            last = finished
    if checked == 0 and not failed:
        return "⏳ Checking now…" if running else "Not checked yet. Press ▶ to run a check."
    found = totals["serious"] + totals["worth_fixing"] + totals["minor"]
    parts = []
    if found:
        badge = "🔴" if totals["serious"] else ("🟠" if totals["worth_fixing"] else "🔵")
        thing = "thing" if found == 1 else "things"
        text = f"{badge} {found} {thing} to look at"
        if totals["serious"]:
            text += f", {totals['serious']} of them serious" if found > 1 else ", and it's serious"
        parts.append(text)
    elif checked:
        parts.append(f"✅ No problems found by {checked} check{'s' if checked != 1 else ''}")
    if failed:
        parts.append(f"⚠️ {failed} check{'s' if failed != 1 else ''} couldn't finish")
    if running:
        parts.append(f"⏳ {running} running")
    if last:
        parts.append(f"last checked {day_word(last, tz_name, now)}")
    return " · ".join(parts)


# ---- the run view --------------------------------------------------------------------

def history_label(run: dict, tz_name: str = "UTC", now: Optional[datetime] = None) -> str:
    result = result_line(run, tz_name, now)
    at = when(run.get("created_at"), tz_name, now)
    line = result["line"]
    # The result line ends with its own time; here the time leads instead.
    if " · " in line and result["state"] not in ("running", "waiting"):
        line = line.rsplit(" · ", 1)[0]
    scheduled = " (scheduled)" if run.get("trigger") == "schedule" else ""
    return f"{at}{scheduled} · {line}"


def short_date(iso: Optional[str]) -> str:
    """"1 Dec 2026" (UTC): for "since the check on …", where no timezone is to hand."""
    moment = _parse_iso(iso)
    return moment.strftime("%d %b %Y").lstrip("0") if moment else ""


def comparison_line(run: dict) -> str:
    """"Compared with the check on 1 Dec 2026: 3 new, 9 still there, 2 no longer reported."

    CORE-71. Empty without a baseline. "No longer reported", never "fixed": a finding
    also goes when a file moves or a setting changes. Gone isn't counted when this run
    was cut short, because a missing finding may just be past the cap.
    """
    comparison, previous = run.get("comparison"), run.get("previous")
    if not comparison or not previous:
        return ""
    parts = [f"{comparison['new']} new", f"{comparison['still']} still there"]
    if comparison.get("gone") is not None:
        parts.append(f"{comparison['gone']} no longer reported")
    when_ = short_date(previous.get("finished_at") or previous.get("created_at"))
    return f"Compared with the check on {when_}: {', '.join(parts)}."


def _last_success_line(run: dict) -> str:
    previous = run.get("previous")
    if not previous:
        return ""
    found = previous.get("found") or 0
    when_ = short_date(previous.get("finished_at") or previous.get("created_at"))
    return (f"The last check that finished, on {when_}, found {found} "
            f"thing{'s' if found != 1 else ''} to look at.")


def plain_summary(run: dict, scanner: Optional[dict] = None) -> str:
    """What happened, without an AI model: plain sentences from what core knows.

    Used when no model is set up, or the model failed (CORE-63). Never says "safe".
    Plain text, paragraphs separated by blank lines.
    """
    scanner = scanner or {}
    name = scanner.get("name") or "The check"
    status = run.get("status")
    message = (run.get("message") or "").strip()
    took = duration(run.get("duration_seconds"))
    paragraphs = []
    if status in ("queued", "running"):
        step = (run.get("step") or "").strip()
        paragraphs.append(f"{name} is still running" + (f": {step[0].lower() + step[1:]}" if step else "") + ".")
        paragraphs.append("We'll explain the results when it finishes.")
        return "\n\n".join(paragraphs)
    if status == "refused":
        paragraphs.append(f"{name} didn't start. " + (message or "The checking service turned the request down."))
        paragraphs.append("Nothing was checked. Fix the reason above, then press ▶ to try again.")
        return "\n\n".join(paragraphs)
    if status == "failed":
        paragraphs.append(f"{name} stopped before it finished" + (f", after {took}" if took else "") + ".")
        if message:
            paragraphs.append(message)
        paragraphs.append("Its results aren't complete, so don't read anything into them yet. "
                          "The scanner's own output is under Technical details.")
        if _last_success_line(run):
            paragraphs.append(_last_success_line(run))
        return "\n\n".join(paragraphs)
    if status == "skipped":
        paragraphs.append(f"{name} didn't run this time" + (f": {message[0].lower() + message[1:]}" if message else "."))
        paragraphs.append("Nothing was checked. It will try again at its next scheduled time, "
                          "or press ▶ to run it now.")
        if _last_success_line(run):
            paragraphs.append(_last_success_line(run))
        return "\n\n".join(paragraphs)
    if status == "cancelled":
        paragraphs.append(f"{name} was stopped before it finished.")
        return "\n\n".join(paragraphs)
    counts = grouped_counts(run.get("summary"))
    found = sum(counts.values())
    if found == 0:
        paragraphs.append(f"{name} finished" + (f" in {took}" if took else "") + " and found no problems "
                          "at the levels it was set to report.")
    else:
        bits = [f"{counts[k]} {w}" for k, _s, _b, w in GROUPS if counts[k]]
        paragraphs.append(f"{name} finished" + (f" in {took}" if took else "") + f" and found {found} "
                          f"thing{'s' if found != 1 else ''} to look at: {', '.join(bits)}.")
        if counts["serious"]:
            paragraphs.append("Start with the serious ones. Open each one under What it found to see what to do.")
    if comparison_line(run):
        paragraphs.append(comparison_line(run))
    if message:
        paragraphs.append(message)
    if scanner.get("not_checked"):
        paragraphs.append(f"What it doesn't check: {scanner['not_checked']}")
    if found == 0:
        paragraphs.append("A clean result means this check didn't find anything, not that the app has no "
                          "problems.")
    return "\n\n".join(paragraphs)
