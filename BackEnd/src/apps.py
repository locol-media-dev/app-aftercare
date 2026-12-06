"""My Apps: the apps a user is building, described through the App survey (CORE-56).

An app is a name plus the user's answers to Web/question-sets/app_survey.yaml: what it
is, where its code is, and where it runs. Apps exist for the services plugins offer
on them, scanners first (plugins/app_scanner.py), so this module is reached only when
an app-scanner plugin is declared; the routes say so (main.py).

Everything here is per-user: get_db_connection() opens the current user's own file.
An app id from another user simply isn't found (a 404, never a 403).

The scan target. A scanner needs a folder, a git URL or an address, not survey
answers. build_target() derives a typed target from the *saved* answers each time a
run is created (CORE-58), and nothing stores it: change an app's folder, save, and the
next run, manual or scheduled, uses the new folder. Answers to questions whose
condition no longer holds are dropped on save, so a folder typed before the user
switched to "In a public git repository" can never be scanned by mistake.

What core checks, and what it can't. Core only checks a folder path's *form*
(absolute, no "..", no NUL, at most 500 characters). It can't see the owner's disk, and
shouldn't. Whether the folder exists and sits inside a folder scanners may read is
the scanner plugin's check (PERS-02). Addresses must be http(s), without credentials
or a fragment; a public address must be https.
"""

import json
import re
import sqlite3
import time
import uuid
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from fastapi import HTTPException

import question_sets
from db_manager import get_db_connection

MAX_APPS = 25
NAME_LIMIT = 80
PATH_LIMIT = 500
URL_LIMIT = 500

# Option texts from app_survey.yaml. Change them in both places.
CODE_HERE = "On this computer"
CODE_GIT = "In a public git repository"
CODE_NONE = "I don't have the code"
RUNS_LOCAL = "Only on my computer while I work on it"
RUNS_PUBLIC = "On the internet"
RUNS_BOTH = "Both"
KIND_BY_ANSWER = {
    "Website or web app": "web",
    "Single-page app (React, Vue, Svelte…)": "spa",
    "API only": "api",
}
OWNER_YES = "Yes, I own it or have written permission"



def too_many() -> str:
    return f"You can have up to {MAX_APPS} apps. Delete one to add another."

NOT_FOUND = "App not found."

_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")


# ---- tables -----------------------------------------------------------------

def ensure_tables(cursor) -> None:
    """Create the apps table (and the scanner tables, scans.py) if they're missing.

    Lazy, like item_stars: an account that never opens My Apps never gets them.
    """
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS apps (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            survey_json TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    import scans
    scans.ensure_tables(cursor)


def _connect() -> sqlite3.Connection:
    conn = get_db_connection()
    ensure_tables(conn.cursor())
    return conn


# ---- the survey -------------------------------------------------------------

def question_dict(q) -> dict:
    """One question in the shape Web's question form renders. Scanner plugins' own
    questions use the same shape (plugins/app_scanner.py), so one renderer does both."""
    out = {"id": q.id, "question": q.question, "help": q.help, "type": q.type,
           "options": list(q.options), "required": q.required, "only_if": q.conditional_on}
    if getattr(q, "browse", ""):
        out["browse"] = q.browse  # CORE-70: Web offers 📁 Browse… beside this answer
    return out


def survey_questions() -> dict:
    """The App survey, page by page."""
    qset = question_sets.app_set()
    return {
        "name": qset.name,
        "description": qset.description,
        "pages": [
            {"key": page.key, "title": page.title, "description": page.description,
             "questions": [question_dict(q) for q in page.questions]}
            for page in qset.pages
        ],
    }


def _bad_url(value: str, label: str, https_only: bool) -> Optional[str]:
    if len(value) > URL_LIMIT:
        return f"{label} must be at most {URL_LIMIT} characters."
    try:
        parts = urlsplit(value)
    except ValueError:
        return f"{label} must be a web address, like https://my-app.example.com."
    allowed = ("https",) if https_only else ("http", "https")
    if parts.scheme not in allowed or not parts.hostname:
        return (f"{label} must start with https://." if https_only
                else f"{label} must start with http:// or https://.")
    if parts.username or parts.password:
        return f"{label} mustn't contain a username or password."
    if parts.fragment or "#" in value:
        return f"{label} mustn't contain a # part."
    if any(c.isspace() for c in value):
        return f"{label} mustn't contain spaces."
    return None


def bad_folder_path(value: str) -> Optional[str]:
    """Why a folder path isn't acceptable in form, or None. Doesn't touch any disk."""
    label = "Folder path"
    if "\0" in value:
        return f"{label} mustn't contain a NUL character."
    if len(value) > PATH_LIMIT:
        return f"{label} must be at most {PATH_LIMIT} characters."
    if not (value.startswith("/") or _WINDOWS_ABSOLUTE.match(value)):
        return f"{label} must be a full path, like C:\\Users\\you\\code\\my-app or /home/you/code/my-app."
    if ".." in re.split(r"[\\/]", value):
        return f"{label} mustn't contain '..'."
    return None


def _normalise_path(value: str) -> str:
    """Trimmed, with a trailing separator removed (but not from a bare root)."""
    value = value.strip()
    while len(value) > 1 and value[-1] in "\\/" and not re.fullmatch(r"[A-Za-z]:[\\/]", value):
        value = value[:-1]
    return value


def _clean_value(question, raw):
    """One answer, typed to its question, or a problem string. Unknown types are text."""
    if question.type == "multiselect":
        if raw in (None, ""):
            return []
        if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
            return ValueError(f"{question.question}: choose from the list.")
        unknown = [v for v in raw if v not in question.options]
        if unknown:
            return ValueError(f"{question.question}: {unknown[0]!r} isn't one of the choices.")
        return list(dict.fromkeys(raw))
    if raw is None:
        return ""
    if not isinstance(raw, str):
        return ValueError(f"{question.question}: expected text.")
    value = raw.strip()
    if question.type == "select" and value and value not in question.options:
        return ValueError(f"{question.question}: {value!r} isn't one of the choices.")
    if len(value) > question_sets.MAX_TEXT_ANSWER:
        return ValueError(f"{question.question}: at most {question_sets.MAX_TEXT_ANSWER} characters.")
    return value


def validate_answers(answers) -> Tuple[dict, List[str]]:
    """(clean answers, problems). Clean answers only cover questions that apply."""
    if not isinstance(answers, dict):
        return {}, ["The answers must be a mapping of question ids to answers."]
    qset = question_sets.app_set()
    clean, problems = {}, []
    for page in qset.pages:
        for question in page.questions:
            value = _clean_value(question, answers.get(question.id))
            if isinstance(value, ValueError):
                problems.append(str(value))
                continue
            clean[question.id] = value
    # Drop what no longer applies (conditions read the clean answers, in page order).
    for page in qset.pages:
        for question in page.questions:
            if not question_sets.condition_holds(question.conditional_on, clean):
                clean.pop(question.id, None)

    for title, missing in question_sets.unanswered(qset, clean).items():
        problems.append(f"{title}: please answer " + "; ".join(missing) + ".")

    name = clean.get("app_name", "")
    if len(name) > NAME_LIMIT:
        problems.append(f"App name must be at most {NAME_LIMIT} characters.")
    if clean.get("code_path"):
        clean["code_path"] = _normalise_path(clean["code_path"])
        problem = bad_folder_path(clean["code_path"])
        if problem:
            problems.append(problem)
    for key, label, https_only in (("code_git_url", "Git URL", True),
                                   ("local_url", "Local address", False),
                                   ("public_url", "Public address", True),
                                   ("api_spec_url", "API description URL", False)):
        if clean.get(key):
            problem = _bad_url(clean[key], label, https_only)
            if problem:
                problems.append(problem)
    return clean, problems


# ---- the target ---------------------------------------------------------------

def build_target(answers: dict) -> dict:
    """The typed scan target (events.ScanTarget) for these saved answers. Built per run."""
    code = None
    if answers.get("code_location") == CODE_HERE and answers.get("code_path"):
        code = {"kind": "local_path", "value": answers["code_path"]}
    elif answers.get("code_location") == CODE_GIT and answers.get("code_git_url"):
        code = {"kind": "git_url", "value": answers["code_git_url"]}
    urls = {"local": answers.get("local_url") or None, "public": answers.get("public_url") or None}
    return {
        "code": code,
        "urls": urls,
        "app_kind": KIND_BY_ANSWER.get(answers.get("app_kind") or "", "unknown"),
        "api_spec_url": answers.get("api_spec_url") or None,
        "owner_confirmed": bool(urls["public"]) and answers.get("owner_confirmed") == OWNER_YES,
    }


def has_needs(target: dict, needs) -> Optional[str]:
    """Why a scanner needing `needs` (code, url) can't run on this target, or None."""
    if "code" in needs and not target.get("code"):
        return "Needs the app's code. Add a folder or git URL in Where the code is."
    urls = target.get("urls") or {}
    if "url" in needs and not (urls.get("local") or urls.get("public")):
        return "Needs a public or local address. Add one in Where it runs."
    return None


# ---- the summary card (CORE-64) -------------------------------------------------

def _short_path(path: str) -> str:
    """The last two parts of a folder path, "…\\code\\my-shop": enough to recognise it."""
    sep = "\\" if "\\" in path else "/"
    parts = [p for p in path.replace("/", sep).split(sep) if p]
    return path if len(parts) <= 2 else "…" + sep + sep.join(parts[-2:])


def _short_git(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    return (parts.netloc + parts.path).rstrip("/").removesuffix(".git") or url


def card(answers: dict) -> dict:
    """The app page's summary card, in plain words. Empty answers are left out."""
    built = ", ".join(answers.get("built_with") or [])
    builder = answers.get("builder") or ""
    if question_sets.is_blank(builder) or builder == "By hand":
        builder = ""
    made = " · ".join(x for x in (built, answers.get("framework") or "",
                                  f"made with {builder}" if builder else "") if x)

    code, code_full = "You haven't said where the code is", ""
    if answers.get("code_location") == CODE_HERE and answers.get("code_path"):
        code_full = answers["code_path"]
        code = f"Folder on this computer {_short_path(code_full)}"
    elif answers.get("code_location") == CODE_GIT and answers.get("code_git_url"):
        code_full = answers["code_git_url"]
        code = f"Public git repository {_short_git(code_full)}"
    elif answers.get("code_location") == CODE_NONE:
        code = "You don't have the code, so only checks on the running app can run"

    where = []
    if answers.get("local_url"):
        where.append(f"on this computer at {answers['local_url']}")
    if answers.get("public_url"):
        where.append(f"on the internet at {answers['public_url']}")
    runs = " · ".join(where) if where else "Not running yet"
    permission = ""
    if answers.get("public_url"):
        permission = ("You've confirmed you own it" if answers.get("owner_confirmed") == OWNER_YES else
                      "Not confirmed yet: only gentle checks will run on the public address")
    return {"description": answers.get("app_description") or "", "made": made,
            "code": code, "code_full": code_full, "runs": runs, "permission": permission}


# ---- CRUD -------------------------------------------------------------------

def _row_to_app(row) -> dict:
    answers = json.loads(row[2])
    target = build_target(answers)
    return {
        "id": row[0],
        "name": row[1],
        "answers": answers,
        "description": answers.get("app_description", ""),
        "built_with": answers.get("built_with", []),
        "framework": answers.get("framework", ""),
        "builder": answers.get("builder", "") if not question_sets.is_blank(answers.get("builder")) else "",
        "has_code": bool(target["code"]),
        "has_url": bool(target["urls"]["local"] or target["urls"]["public"]),
        "card": card(answers),
        "created_at": row[3],
        "updated_at": row[4],
    }


def _load(conn, app_id: str) -> Optional[dict]:
    row = conn.execute("SELECT id, name, survey_json, created_at, updated_at FROM apps WHERE id = ?",
                       (app_id,)).fetchone()
    return _row_to_app(row) if row else None


def list_apps() -> List[dict]:
    """The user's apps, A–Z, each with its last-scan summary (scans.py)."""
    import scans
    conn = _connect()
    try:
        rows = conn.execute("SELECT id, name, survey_json, created_at, updated_at FROM apps "
                            "ORDER BY name COLLATE NOCASE").fetchall()
        apps = [_row_to_app(r) for r in rows]
        summaries = scans.app_summaries(conn)
        conn.commit()
    finally:
        conn.close()
    for app in apps:
        app.update(summaries.get(app["id"], {"worst_open_severity": None, "last_scan_at": None}))
    return apps


def get_app(app_id: str) -> dict:
    conn = _connect()
    try:
        app = _load(conn, app_id)
    finally:
        conn.close()
    if app is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return app


def get_answers(app_id: str) -> Optional[dict]:
    """The saved answers, or None. For building a run's target (plugins/app_scanner.py)."""
    conn = _connect()
    try:
        row = conn.execute("SELECT survey_json FROM apps WHERE id = ?", (app_id,)).fetchone()
    finally:
        conn.close()
    return json.loads(row[0]) if row else None


def _refuse(problems: List[str]):
    raise HTTPException(status_code=422, detail={"problems": problems})


def create_app(answers) -> dict:
    clean, problems = validate_answers(answers)
    if problems:
        _refuse(problems)
    conn = _connect()
    try:
        count = conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0]
        if count >= MAX_APPS:
            _refuse([too_many()])
        now = time.time()
        app_id = str(uuid.uuid4())
        try:
            conn.execute("INSERT INTO apps (id, name, survey_json, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (app_id, clean["app_name"], json.dumps(clean), now, now))
        except sqlite3.IntegrityError:
            _refuse([f"You already have an app called {clean['app_name']!r}. Choose another name."])
        conn.commit()
        return _load(conn, app_id)
    finally:
        conn.close()


def update_app(app_id: str, answers) -> dict:
    clean, problems = validate_answers(answers)
    if problems:
        _refuse(problems)
    conn = _connect()
    try:
        if _load(conn, app_id) is None:
            raise HTTPException(status_code=404, detail=NOT_FOUND)
        try:
            conn.execute("UPDATE apps SET name = ?, survey_json = ?, updated_at = ? WHERE id = ?",
                         (clean["app_name"], json.dumps(clean), time.time(), app_id))
        except sqlite3.IntegrityError:
            _refuse([f"You already have an app called {clean['app_name']!r}. Choose another name."])
        conn.commit()
        return _load(conn, app_id)
    finally:
        conn.close()


def delete_app(app_id: str, user_id: str) -> dict:
    """Delete the app, its scanner settings and its runs, and tell the scanner plugins.

    The per-user rows go first. The shared schedule index and run index rows, and the
    app.deleted events, are one shared-DB transaction afterwards (app_scanner.py).
    """
    import scans
    from plugins import app_scanner
    conn = _connect()
    try:
        if _load(conn, app_id) is None:
            raise HTTPException(status_code=404, detail=NOT_FOUND)
        run_ids = scans.delete_for_app(conn, app_id)
        conn.execute("DELETE FROM apps WHERE id = ?", (app_id,))
        conn.commit()
    finally:
        conn.close()
    app_scanner.forget_app(user_id, app_id, run_ids)
    return {"id": app_id, "deleted": True}
