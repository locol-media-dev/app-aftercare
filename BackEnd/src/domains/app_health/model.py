"""D4 app_health: the rules for a scanner's settings (04a §2.7).

Option and schedule validation, and the words a refused or unanswered run shows. Pure:
no database, no plugin call. The plugin adapter (plugins/app_scanner.py) uses the same
validation to read a plugin's catalogue defaults, so a default can't be one the
Scanners tab would refuse.
"""
import re
from typing import List, Optional, Tuple

from plain_text import clean_message

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
OPTION_ANSWER_LIMIT = 1000
REFUSAL_CODES = ("busy", "target_not_allowed", "not_ready", "invalid")
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

NO_ANSWER = "The scanner didn't answer. Try again later."
NOT_AVAILABLE = "No longer available."
NOT_ENABLED = "Turn this scanner on for the app and save first."
REFUSALS = {
    "busy": "The scanner queue is full. Try again in a few minutes.",
    "target_not_allowed": "The scanner can't use this app's folder or address.",
    "not_ready": "The scanner isn't ready yet.",
    "invalid": "The scanner couldn't use these settings.",
}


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


def schedule_on(schedule: dict) -> bool:
    """Whether a schedule runs at all (Daily or Weekly, not Off)."""
    return bool(schedule) and schedule.get("kind") in ("daily", "weekly")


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
