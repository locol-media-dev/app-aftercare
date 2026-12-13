"""G1 identity: account self-service (04a §3, §5; API-GAP-28).

Every change asks for the password again, so a session left open, or a stolen session
token, can't take the account over or delete it. The routes are rate-limited per user
as well, which also bounds password guessing through them.

Registration and login stay in user_management.py; this module is the account's own
page: read it, change the password or email, export everything, close it.

Limits, stated plainly:
- Session tokens are stateless JWTs, so changing the password doesn't end other
  sessions; they last until they expire (24 h). Closing the account does end them: every
  request checks that the account is still active (ensure_user_context).
- Assistant tokens survive a password change (they're revoked on the AI assistants page)
  and are deleted with the account.
- A closed account's Bifrost customer and virtual key stay in Bifrost: core can't delete
  them yet. The username stays taken so no one inherits them (repository.py).
"""
from datetime import datetime, timezone
from fastapi import HTTPException

from domains.identity import repository

PASSWORD_INCORRECT = "That password isn't right."
ACCOUNT_GONE = "This account no longer exists."


def _problem(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _account(user_id: str) -> dict:
    row = repository.account_row(user_id)
    if row is None:
        raise _problem(401, "account_gone", ACCOUNT_GONE)
    return row


def _check_password(row: dict, password: str) -> None:
    from user_management import _verify_password
    try:
        ok = bool(password) and _verify_password(password, row["password_hash"])
    except ValueError:  # not a bcrypt hash
        ok = False
    if not ok:
        raise _problem(403, "password_incorrect", PASSWORD_INCORRECT)


def _public(row: dict) -> dict:
    return {k: row[k] for k in ("id", "username", "email", "created_at", "last_login")}


def is_active(user_id: str) -> bool:
    """Whether the account exists and is open: every authenticated request asks."""
    return repository.is_active(user_id)


def get_account(user_id: str) -> dict:
    """{id, username, email, created_at, last_login}. Never the password hash."""
    return _public(_account(user_id))


def change_password(user_id: str, current_password: str, new_password: str) -> None:
    """403 password_incorrect, 422 invalid_password (the registration rules)."""
    import password_policy
    from user_management import _hash_password
    row = _account(user_id)
    _check_password(row, current_password)
    problems = password_policy.problems(new_password or "")
    if problems:
        raise _problem(422, "invalid_password", " ".join(problems), problems=problems)
    repository.set_password_hash(user_id, _hash_password(new_password))


def change_email(user_id: str, password: str, email: str) -> dict:
    """403 password_incorrect, 422 invalid_email. Not unique, as at registration."""
    from user_management import _email_problem
    row = _account(user_id)
    _check_password(row, password)
    email = (email or "").strip()
    problem = _email_problem(email)
    if problem:
        raise _problem(422, "invalid_email", problem)
    repository.set_email(user_id, email)
    return get_account(user_id)


def export_account(user_id: str, password: str) -> dict:
    """Everything stored for the account: the account itself and every table in the
    user's own file. LLM keys are masked; the password hash is never included."""
    from domains.llm.service import mask_api_key
    from db_manager import user_context
    row = _account(user_id)
    _check_password(row, password)
    with user_context(user_id, pinned=True):
        tables = repository.user_tables()
    for llm in tables.get("llms", []):
        llm["APIkey"] = mask_api_key(llm.get("APIkey"))
    return {
        "format": "app-aftercare-export",
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "account": _public(row),
        "tables": tables,
    }


def close_account(user_id: str, password: str) -> None:
    """Delete the account: the user's file, what the shared database keeps for them, and
    any session or assistant access. Plugins hear `user.deleted` (deleted_by "self") and
    each app-scanner plugin `app.deleted` for the apps it had timers for, in the same
    transaction. The username stays taken (see repository.CLOSED_PASSWORD_HASH)."""
    from accounts import _remove_user_files
    from db_manager import get_user_db_path
    from plugins.events import AppDeleted, UserDeleted
    from plugins.outbox import enqueue
    row = _account(user_id)
    _check_password(row, password)

    def events(conn, scanner_apps):
        enqueue("user.deleted", UserDeleted(user_id=user_id, deleted_by=SELF), conn)
        for app_id, plugin in scanner_apps:
            enqueue("app.deleted", AppDeleted(user_id=user_id, app_id=app_id), conn, recipient=plugin)

    repository.close_account(user_id, events)
    print(f"[ACCOUNT] closed user={user_id} by=self")
    left = _remove_user_files(get_user_db_path(user_id))
    if left:
        print(f"[ERROR] [ACCOUNT] closed user={user_id} but {left} is still there; remove it by hand")


# ---- start page (CORE-47) ----------------------------------------------------------
# Which screen the user lands on after logging in, kept in their own user_settings so it
# follows them to any device. A fixed token, never a URL or page path: Web maps
# "hot_list" to a page it registered itself, and anything else stored reads as "home".
# One narrow pair per setting on purpose: a generic key/value route would offer
# pipeline_llm_id and every future key through a second door without their checks.
START_PAGE_KEY = "start_page"
DEFAULT_START_PAGE = "home"
ALLOWED_START_PAGES = ("home", "hot_list")


def get_start_page() -> dict:
    value = repository.user_setting(START_PAGE_KEY)
    return {"start_page": value if value in ALLOWED_START_PAGES else DEFAULT_START_PAGE}


def set_start_page(page: str) -> dict:
    """422 invalid_start_page for anything but home or hot_list."""
    if page not in ALLOWED_START_PAGES:
        raise _problem(422, "invalid_start_page", f"The start page is one of {', '.join(ALLOWED_START_PAGES)}.")
    repository.set_user_setting(START_PAGE_KEY, page)
    return get_start_page()


# user.deleted's deleted_by for an account its owner closed (contract 2.2).
SELF = "self"
