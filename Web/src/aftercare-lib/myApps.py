"""🧩 My Apps: the apps you're building, and the checks on each one (CORE-56/57/58, CORE-64).

The people using this aren't technical, so every view leads with plain words and keeps
the tool's own detail one click away.

Views on one page:
- the list of apps (or, empty, one sentence and ➕ Add an app);
- adding an app, or ✏️ editing one: the App survey's three pages;
- one app (CORE-64):
  1. a **summary card**: what the app is, where its code is, where it runs, and one
     overall line across every check;
  2. the **board**: one compact row per turned-on scanner, grouped by what it looks at,
     with its last result in plain words, its schedule and next run, and ▶ 🗓 📄 ⚙️;
  3. **More checks you can turn on**, collapsed;
  4. the **run view**, a large dialog opened by 📄: What happened (the plain-words
     reading, CORE-63), What it found (with 💡 Explain this, CORE-60), Technical details
     (timeline, settings, the scanner's own output, CORE-62) and Earlier runs.

Registered only while an app-scanner plugin is declared (main.py, CORE-61). Everything
a scanner plugin says (names, explanations, questions, messages, step labels, output)
and everything a scan found is untrusted text: shown through escape_markdown, st.text
or st.code, never as HTML. The AI model's readings are HTML through
sanitize_generated_html, the same path as generated drafts. A reference is a link only
when it's https.

The plain lines (row results, the overall line, schedules, "What happened" without a
model) are composed by BackEnd's scan_wording.py, so every screen says the same thing.

Dialogs open from the main script, never from inside the live fragment: a button sets
a session flag and reruns the app, and the dialog is drawn on that run.
"""

import html
import re
from contextlib import contextmanager
from urllib.parse import quote

import requests
import streamlit as st

from apiClient import AFTERCARE_API_URL, api_delete, api_get, api_post, api_put, get_api_headers
from folderPicker import open_folder_picker
from helpLinks import title_with_help
from htmlSanitize import sanitize_generated_html
from myAppsClient import app_badge, fetch_apps, invalidate_sidebar_apps, open_app
from plainText import bullet_list, escape_markdown
from questionForm import render_questions

SCHEDULE_KINDS = {"off": "Not scheduled", "daily": "Every day", "weekly": "Every week"}
DAYS = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday",
        "sat": "Saturday", "sun": "Sunday"}
ACTIVE = ("queued", "running")
TIMEOUT = 15
EXPLAIN_TIMEOUT = 200          # an AI reading can take a while; under the 240 s ingress limit
FILTER_AFTER = 6               # show the board's filter once more checks than this are on
GROUP_TITLES = {"serious": "Serious", "worth_fixing": "Worth fixing", "minor": "Minor"}
SEVERITY_GROUP = {"critical": "serious", "high": "serious", "medium": "worth_fixing", "low": "minor", "info": "minor"}
GROUP_BADGE = {"serious": "🔴", "worth_fixing": "🟠", "minor": "🔵"}
NEEDS_ATTENTION = ("failed", "serious", "worth_fixing", "minor")

# Session keys this page owns (cleared at logout: session.py).
VIEW_KEY = "my_apps_view_run"        # the run the run view shows
SETTINGS_KEY = "my_apps_settings"    # the scanner the ⚙️ dialog shows
EDIT_KEY = "my_apps_editing"         # editing the selected app's info
LIVE_KEY = "my_apps_board_live"      # the board is refreshing while a check runs
READINGS_KEY = "my_apps_readings"    # {run_id: reading or error}, this session only
FINDING_KEY = "my_apps_finding_explanations"


# ---- API ----------------------------------------------------------------------

def _get(path, quiet=False):
    """The JSON BackEnd answered, or None (with a message shown unless quiet)."""
    try:
        response = api_get(f"{AFTERCARE_API_URL}{path}", headers=get_api_headers(), timeout=TIMEOUT)
    except requests.exceptions.RequestException:
        if not quiet:
            st.error("Couldn't reach App Aftercare. Try again in a moment.")
        return None
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        if not quiet:
            st.error("Couldn't load this. Try again in a moment.")
        return None
    return response.json()


def _detail_message(response):
    try:
        detail = response.json().get("detail")
    except ValueError:
        return None
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        return detail["message"]
    return detail if isinstance(detail, str) else None


def _problems(response):
    """The problems list from a 422, or the detail of another error, as plain strings."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        return ["Something went wrong. Try again in a moment."]
    if isinstance(detail, dict) and isinstance(detail.get("problems"), list):
        return [str(p) for p in detail["problems"]]
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        return [detail["message"]]
    if isinstance(detail, str):
        return [detail]
    return ["Some answers need another look."]


def _send(method, path, body=None, timeout=TIMEOUT):
    """(ok, json or problems)."""
    call = {"POST": api_post, "PUT": api_put, "DELETE": api_delete}[method]
    try:
        kwargs = {"headers": get_api_headers(), "timeout": timeout}
        if body is not None:
            kwargs["json"] = body
        response = call(f"{AFTERCARE_API_URL}{path}", **kwargs)
    except requests.exceptions.RequestException:
        return False, ["Couldn't reach App Aftercare. Try again in a moment."]
    if response.status_code == 429:
        return False, ["You've started a lot of checks this hour. Try again later."]
    if response.status_code >= 400:
        return False, _problems(response)
    return True, response.json()


def _show_problems(problems):
    st.error("Please fix these:\n\n" + bullet_list(problems))


def _run_path(app_id, run_id):
    """A run's path: runs are reached through their app (/api/v2/apps/{app}/runs/{run})."""
    return f"/api/v2/apps/{quote(str(app_id), safe='')}/runs/{quote(str(run_id), safe='')}"


def _scanner_path(scanner_id):
    """plugin/scanner as two URL path segments."""
    plugin, _, scanner = scanner_id.partition("/")
    return f"{quote(plugin, safe='')}/{quote(scanner, safe='')}"


def _plain(text):
    """Untrusted plain text as markdown paragraphs (blank lines kept, each escaped)."""
    paragraphs = [p for p in re.split(r"\n\s*\n", str(text or "")) if p.strip()]
    return "\n\n".join(escape_markdown(p) for p in paragraphs)


# ---- the survey -----------------------------------------------------------------

def _survey():
    if "my_apps_survey" not in st.session_state:
        questions = _get("/api/v2/questionnaires/app")
        if questions is None:
            return None
        st.session_state.my_apps_survey = questions
    return st.session_state.my_apps_survey


def _render_survey(saved, key_prefix):
    """All three pages, one after another. Returns the answers shown."""
    survey = _survey()
    if survey is None:
        return None
    values = {}
    for page in survey["pages"]:
        st.subheader(page["title"])
        if page.get("description"):
            st.caption(page["description"])
        render_questions(page["questions"], saved, key_prefix, values,
                         finders={"folders": open_folder_picker})  # 📁 Browse… (CORE-70)
    return values


# ---- the list ---------------------------------------------------------------------

def _render_list():
    state = fetch_apps()
    if state is None:
        st.error("Couldn't load your apps. Try again in a moment.")
        if st.button("🔄 Retry", key="my_apps_retry"):
            st.rerun()
        return
    apps = state["apps"]
    if st.button("➕ Add an app", key="my_apps_add"):
        st.session_state.my_apps_adding = True
        st.rerun()
    if not apps:
        st.info("An app is something you're building. Describe it once, then turn on checks "
                "that look at its code and its running site.")
        return
    for app in apps:
        with st.container(border=True):
            name_col, info_col, open_col = st.columns([3, 4, 1], vertical_alignment="center")
            with name_col:
                st.markdown(f"**{app_badge(app)} {escape_markdown(app['name'])}**")
            with info_col:
                bits = [escape_markdown(", ".join(app.get("built_with") or []))] if app.get("built_with") else []
                bits.append(f"last checked {escape_markdown(_list_when(app['last_scan_at']))}"
                            if app.get("last_scan_at") else "not checked yet")
                st.caption(" · ".join(bits))
            with open_col:
                if st.button("Open", key=f"my_apps_open_{app['id']}", use_container_width=True):
                    open_app(app["id"])
                    st.rerun()


def _list_when(iso):
    from datetime import datetime, timezone
    try:
        moment = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone()
    except (TypeError, ValueError):
        return ""
    return moment.strftime("%d %b, %H:%M").lstrip("0")


# ---- adding and editing an app ----------------------------------------------------------

def _render_new_app():
    st.markdown("Describe the app once. The checks use it to find the code and the running site.")
    values = _render_survey({}, "my_apps_new")
    if values is None:
        return
    save_col, cancel_col = st.columns([1, 5])
    with save_col:
        save = st.button("💾 Save app", key="my_apps_new_save", type="primary")
    with cancel_col:
        if st.button("Cancel", key="my_apps_new_cancel"):
            st.session_state.my_apps_adding = False
            st.rerun()
    if save:
        ok, result = _send("POST", "/api/v2/apps", {"answers": values})
        if not ok:
            _show_problems(result)
            return
        invalidate_sidebar_apps()
        for key in [k for k in st.session_state if str(k).startswith("my_apps_new_")]:
            del st.session_state[key]
        open_app(result["id"])
        st.session_state.my_apps_flash = "App saved. Now turn on its checks below."
        st.rerun()


def _render_edit(app):
    """✏️ Edit app info: the survey, pre-filled. Save or Cancel goes back to the app page."""
    st.subheader(f"✏️ {escape_markdown(app['name'])}")
    prefix = f"my_apps_{app['id']}_{int(app.get('updated_at') or 0)}"
    values = _render_survey(app["answers"], prefix)
    if values is None:
        return
    save_col, cancel_col = st.columns([1, 5])
    with save_col:
        save = st.button("💾 Save", key=f"{prefix}_save", type="primary")
    with cancel_col:
        if st.button("Cancel", key=f"{prefix}_cancel"):
            st.session_state.pop(EDIT_KEY, None)
            st.rerun()
    if save:
        ok, result = _send("PUT", f"/api/v2/apps/{app['id']}", {"answers": values})
        if not ok:
            _show_problems(result)
        else:
            invalidate_sidebar_apps()
            st.session_state.pop(EDIT_KEY, None)
            st.session_state.my_apps_flash = "Saved. The next check uses these answers."
            st.rerun()

    st.divider()
    with st.expander("🗑️ Delete app"):
        st.write("This deletes the app, its check settings and all its results.")
        sure = st.checkbox("Yes, delete it", key=f"{prefix}_delete_sure")
        if st.button("Delete app", key=f"{prefix}_delete", disabled=not sure):
            ok, result = _send("DELETE", f"/api/v2/apps/{app['id']}")
            if not ok:
                _show_problems(result)
            else:
                invalidate_sidebar_apps()
                for key in ("selected_app", EDIT_KEY, VIEW_KEY):
                    st.session_state.pop(key, None)
                st.session_state.my_apps_flash = "App deleted."
                st.rerun()


# ---- the summary card ---------------------------------------------------------------

def _render_card(board):
    app = board["app"]
    card = app.get("card") or {}
    with st.container(border=True):
        name_col, edit_col = st.columns([5, 1], vertical_alignment="center")
        with name_col:
            badge = app_badge(app) if "worst_open_severity" in app else ""
            st.markdown(f"### {badge} {escape_markdown(app['name'])}")
        with edit_col:
            if st.button("✏️ Edit app info", key="my_apps_edit", use_container_width=True):
                st.session_state[EDIT_KEY] = True
                st.rerun()
        if card.get("description"):
            st.markdown(escape_markdown(card["description"]))
        lines = []
        if card.get("made"):
            lines.append(escape_markdown(card["made"]))
        if card.get("code"):
            lines.append(f"**Code:** {escape_markdown(card['code'])}")
        runs = card.get("runs")
        if runs:
            line = f"**Runs:** {escape_markdown(runs)}"
            if card.get("permission"):
                line += f" · {escape_markdown(card['permission'])}"
            lines.append(line)
        if lines:
            st.markdown("  \n".join(lines), help=card.get("code_full") or None)
        st.divider()
        st.markdown(f"**Overall:** {escape_markdown(board.get('overall', ''))}")


# ---- the board -------------------------------------------------------------------------

def _row_matches(row, show):
    state = (row.get("result") or {}).get("state")
    if show == "Needs attention":
        return state in NEEDS_ATTENTION
    if show == "Scheduled":
        return (row.get("schedule") or {}).get("kind") in ("daily", "weekly")
    return True


def _render_board(board):
    rows = board.get("rows") or []
    head_col, run_col, show_col = st.columns([4, 1.2, 1.6], vertical_alignment="bottom")
    with head_col:
        st.markdown("#### Checks on this app")
    with run_col:
        startable = [r for r in rows if r.get("available", True) and r.get("ready", True)
                     and not r.get("blocked") and (r.get("last_run") or {}).get("status") not in ACTIVE]
        if rows and st.button("▶ Run all", key="my_apps_run_all", disabled=not startable,
                              help="Start every check below that's ready and not already running"):
            _run_all(board["app"]["id"])
    show = "All"
    with show_col:
        if len(rows) > FILTER_AFTER:
            show = st.selectbox("Show", ("All", "Needs attention", "Scheduled"), key="my_apps_board_filter",
                                label_visibility="collapsed")
    if not rows:
        if board.get("recommended"):
            st.info("No checks are turned on yet. The recommended ones fit this app and start right away.")
            if st.button("✨ Turn on the recommended checks", key="my_apps_recommended", type="primary"):
                _turn_on_recommended(board["app"]["id"])
        else:
            st.info("No checks are turned on yet. See below for the ones you can add.")
        return
    groups = board.get("groups") or {}
    for group in ("code", "url", "other"):
        in_group = [r for r in rows if r.get("group") == group and _row_matches(r, show)]
        if not in_group:
            continue
        st.caption(escape_markdown(groups.get(group, "")).upper())
        for row in in_group:
            _render_row(board["app"], row)
    if show != "All" and not any(_row_matches(r, show) for r in rows):
        st.caption("Nothing to show with this filter.")
    st.caption(f"Schedules use this computer's time zone: {escape_markdown(board.get('timezone', 'UTC'))}.")


def _render_row(app, row):
    key = f"my_apps_row_{row['id'].replace('/', '__')}"
    result = row.get("result") or {}
    last = row.get("last_run") or {}
    active = last.get("status") in ACTIVE
    available = row.get("available", True)
    with st.container(border=True):
        name_col, result_col, when_col, run_col, plan_col, view_col, gear_col = st.columns(
            [2.3, 3.6, 2.0, 0.55, 0.55, 0.55, 0.55], vertical_alignment="center")
        with name_col:
            summary = row.get("summary") or ""
            short = summary if len(summary) <= 42 else summary[:40].rstrip() + "…"
            st.markdown(f"**{escape_markdown(row['name'])}**", help=summary or None)
            if short:
                st.caption(escape_markdown(short))
        with result_col:
            st.markdown(escape_markdown(result.get("line", "")),
                        help=(result.get("hover") or result.get("note") or None))
            if result.get("state") == "clean" and result.get("note"):
                st.caption(escape_markdown(result["note"]))
            if result.get("state") == "running" and isinstance(result.get("progress"), int):
                st.progress(max(0, min(100, result["progress"])) / 100)
            if not available:
                st.caption(escape_markdown(row.get("message") or "No longer available."))
            elif row.get("blocked"):
                st.caption(f"Can't run for this app: {escape_markdown(row['blocked'])} Use ✏️ Edit app info.")
            elif not row.get("ready", True):
                st.caption(escape_markdown(row.get("message") or "This check isn't ready yet."))
        with when_col:
            st.markdown(escape_markdown(row.get("schedule_line", "")))
            if row.get("next_run_line"):
                st.caption(escape_markdown(row["next_run_line"]))
        with run_col:
            can_run = available and row.get("ready", True) and not row.get("blocked") and not active
            if st.button("■" if active else "▶", key=f"{key}_run", disabled=not can_run,
                         help="Running…" if active else "Run this check now"):
                _run_now(app["id"], row["id"])
        with plan_col:
            with st.popover("🗓", help="Change when it runs", disabled=not available):
                _render_schedule_form(app, row, key)
        with view_col:
            if st.button("📄", key=f"{key}_view", disabled=not last,
                         help="See what happened" if last else "Not run yet"):
                st.session_state[VIEW_KEY] = last["id"]
                st.rerun(scope="app")
        with gear_col:
            if st.button("⚙️", key=f"{key}_settings", help="Settings, or turn this check off"):
                st.session_state[SETTINGS_KEY] = row["id"]
                st.rerun(scope="app")


def _render_schedule_form(app, row, key):
    schedule = row.get("schedule") or {"kind": "off"}
    kinds = list(SCHEDULE_KINDS)
    kind = schedule.get("kind") if schedule.get("kind") in kinds else "off"
    kind = st.selectbox("When should it run?", kinds, index=kinds.index(kind), format_func=SCHEDULE_KINDS.get,
                        key=f"{key}_kind")
    out = {"kind": kind}
    if kind == "weekly":
        days = list(DAYS)
        day = schedule.get("day") if schedule.get("day") in days else "mon"
        out["day"] = st.selectbox("Day", days, index=days.index(day), format_func=DAYS.get, key=f"{key}_day")
    if kind != "off":
        out["time"] = st.time_input("Time", value=_parse_time(schedule.get("time", "09:00")), step=900,
                                    key=f"{key}_time").strftime("%H:%M")
    if st.button("💾 Save", key=f"{key}_schedule_save", type="primary"):
        ok, result = _send("PUT", f"/api/v2/apps/{app['id']}/scanners/{_scanner_path(row['id'])}", {"schedule": out})
        if not ok:
            _show_problems(result)
        else:
            st.session_state.my_apps_flash = f"{row['name']}: schedule saved."
            st.rerun(scope="app")


def _parse_time(text):
    from datetime import time as dtime
    try:
        hours, minutes = (int(p) for p in str(text).split(":"))
        return dtime(hours, minutes)
    except (ValueError, TypeError):
        return dtime(9, 0)


def _started_flash(runs, verb="Started"):
    started = [r for r in runs if r.get("status") in ACTIVE]
    refused = [r for r in runs if r.get("status") not in ACTIVE]
    if started:
        st.session_state.my_apps_flash = (f"{verb} {len(started)} check{'s' if len(started) != 1 else ''}. "
                                          "Each row shows how it's going.")
    if refused:
        st.session_state.my_apps_flash_warning = (
            f"{len(refused)} couldn't start: "
            + "; ".join(f"{r.get('name') or r.get('scanner', '')}: {r.get('message', '')}" for r in refused))


def _run_now(app_id, scanner_id):
    ok, result = _send("POST", f"/api/v2/apps/{app_id}/scanners/{_scanner_path(scanner_id)}/run")
    if not ok:
        st.session_state.my_apps_flash_warning = " ".join(result)
    elif result.get("status") in ACTIVE:
        st.session_state.my_apps_flash = "Check started. Its row shows how it's going."
    else:
        st.session_state.my_apps_flash_warning = f"The check didn't start: {result.get('message', '')}"
    st.session_state[LIVE_KEY] = True
    st.rerun(scope="app")


def _run_all(app_id):
    ok, result = _send("POST", f"/api/v2/apps/{app_id}/run-all")
    if not ok:
        st.session_state.my_apps_flash_warning = " ".join(result)
    else:
        _started_flash(result.get("runs") or [])
    st.session_state[LIVE_KEY] = True
    st.rerun(scope="app")


def _turn_on_recommended(app_id):
    ok, result = _send("POST", f"/api/v2/apps/{app_id}/recommended")
    if not ok:
        _show_problems(result)
        return
    _started_flash(result.get("runs") or [], verb="Turned on and started")
    st.session_state[LIVE_KEY] = True
    st.rerun(scope="app")


# ---- more checks ---------------------------------------------------------------------

def _render_more(board):
    more = board.get("more") or []
    if not more:
        return
    app_id = board["app"]["id"]
    with st.expander(f"More checks you can turn on ({len(more)})"):
        if board.get("rows") and board.get("recommended"):
            if st.button("✨ Turn on the recommended checks", key="my_apps_recommended_more"):
                _turn_on_recommended(app_id)
        for scanner in more:
            key = f"my_apps_more_{scanner['id'].replace('/', '__')}"
            text_col, action_col = st.columns([5, 1.4], vertical_alignment="center")
            with text_col:
                st.markdown(f"**{escape_markdown(scanner['name'])}**" +
                            (f" · {escape_markdown(scanner['summary'])}" if scanner.get("summary") else ""),
                            help=scanner.get("explanation") or None)
                if scanner.get("blocked"):
                    st.caption(f"Can't run for this app: {escape_markdown(scanner['blocked'])} "
                               "Use ✏️ Edit app info.")
                elif not scanner.get("ready", True):
                    st.caption(escape_markdown(scanner.get("message") or "This check isn't ready yet."))
            with action_col:
                if scanner.get("ready", True) and not scanner.get("blocked"):
                    with st.popover("Turn on", use_container_width=True):
                        st.markdown("Run it now?")
                        if st.button("Turn on and run it now", key=f"{key}_on_run", type="primary"):
                            _turn_on(app_id, scanner, run_now=True)
                        if st.button("Turn on, run it later", key=f"{key}_on"):
                            _turn_on(app_id, scanner, run_now=False)


def _turn_on(app_id, scanner, run_now):
    ok, result = _send("PUT", f"/api/v2/apps/{app_id}/scanners/{_scanner_path(scanner['id'])}",
                       {"enabled": True, "run_now": run_now})
    if not ok:
        _show_problems(result)
        return
    runs = result.get("runs") or []
    if run_now:
        _started_flash(runs, verb="Turned on and started")
        st.session_state[LIVE_KEY] = True
    else:
        st.session_state.my_apps_flash = f"{scanner['name']} is on. Press ▶ on its row to run it."
    st.rerun(scope="app")


# ---- ⚙️ settings dialog ------------------------------------------------------------------

def _open_settings(app, row):
    st.session_state.pop(SETTINGS_KEY, None)  # open once; see _open_run_view
    st.dialog(f"⚙️ {row['name']}"[:80])(_settings_body)(app, row)


def _settings_body(app, row):
    key = f"my_apps_settings_{row['id'].replace('/', '__')}"
    if row.get("explanation"):
        with st.expander("📖 What does this check do?"):
            st.text(row["explanation"])
            if row.get("not_checked"):
                st.caption(f"What it doesn't check: {escape_markdown(row['not_checked'])}")
    options = row.get("options") or (row.get("defaults") or {}).get("options") or {}
    values = render_questions(row.get("questions") or [], options, f"{key}_opt") if row.get("questions") else {}
    if not row.get("questions"):
        st.caption("This check has no settings.")
    save_col, off_col = st.columns([1, 1])
    with save_col:
        if row.get("questions") and st.button("💾 Save", key=f"{key}_save", type="primary"):
            ok, result = _send("PUT", f"/api/v2/apps/{app['id']}/scanners/{_scanner_path(row['id'])}",
                               {"options": values})
            if not ok:
                _show_problems(result)
            else:
                st.session_state.pop(SETTINGS_KEY, None)
                st.session_state.my_apps_flash = f"{row['name']}: settings saved. The next run uses them."
                st.rerun()
    with off_col:
        with st.popover("Turn this check off", use_container_width=True):
            st.write("It stops running and its schedule stops. Its results are kept, and you can turn it "
                     "on again under More checks.")
            if st.button("Yes, turn it off", key=f"{key}_off"):
                ok, result = _send("PUT", f"/api/v2/apps/{app['id']}/scanners/{_scanner_path(row['id'])}",
                                   {"enabled": False})
                if not ok:
                    _show_problems(result)
                else:
                    st.session_state.pop(SETTINGS_KEY, None)
                    st.session_state.my_apps_flash = f"{row['name']} is off."
                    st.rerun()


# ---- 📄 the run view -------------------------------------------------------------------

def _open_run_view(run_id, board):
    """Open the run view once. The flag is cleared as it opens, so closing the dialog (✕,
    Esc, a click outside) leaves it closed on the next rerun. Clicks inside the dialog
    rerun only the dialog, which fetches its run again each time."""
    st.session_state.pop(VIEW_KEY, None)
    run = _get(_run_path(board['app']['id'], run_id), quiet=True)
    if run is None:
        st.session_state.my_apps_flash_warning = "That run is no longer kept."
        return
    row = next((r for r in board.get("rows") or [] if r["id"] == run.get("scanner")), {})
    name = row.get("name") or run.get("scanner", "")
    title = f"{name} · {_dialog_when(run)}"[:90]
    st.dialog(title, width="large")(_run_view_body)(run_id, row, board)


def _dialog_when(run):
    return _list_when(run.get("finished_at") or run.get("created_at")) or "run"


def _run_view_body(run_id, row, board):
    run = _get(_run_path(board['app']['id'], run_id), quiet=True)
    if run is None:
        st.info("That run is no longer kept.")
        return
    if run.get("status") in ACTIVE:
        _render_running(run)
    else:
        st.markdown("#### What happened")
        _render_reading(run)
        if run.get("findings"):
            st.markdown("#### What it found")
            _render_findings(run, row)
    # Open for a failure (the output usually says why), and kept open while the output is
    # switched on: the toggle reruns the dialog, which would otherwise close the section
    # around the output the user just asked for.
    showing_output = bool(st.session_state.get(f"my_apps_output_{run['id']}"))
    with st.expander("Technical details", expanded=run.get("status") == "failed" or showing_output):
        _render_technical(run)
    _render_earlier_runs(run, row, board)


def _render_running(run):
    st.markdown("#### What's happening")
    st.markdown(_plain(run.get("plain_summary", "")))
    if isinstance(run.get("progress"), int):
        st.progress(max(0, min(100, run["progress"])) / 100)
    if run.get("quiet"):
        st.caption("No news from the scanner for 5 minutes. Some checks are slow; it stops on its own at "
                   "the scanner's time limit.")
    if st.button("↻ Refresh", key=f"my_apps_view_refresh_{run['id']}"):
        st.rerun(scope="fragment")


@contextmanager
def _asking_ai(spinner_text: str, notice: str):
    """While the AI model writes something: a notice that says what's going on and that it
    takes a while, plus a spinner. Both go once the answer is in. A reading is saved with
    the run, so the wait happens once; this makes that first wait not look like a hang."""
    box = st.empty()
    box.info(notice, icon="🤖")
    try:
        with st.spinner(spinner_text):
            yield
    finally:
        box.empty()


READING_NOTICE = ("Your AI model is reading what the check found and writing it up in plain words. "
                  "The first time can take a minute or so. After that it's saved with this run, so it "
                  "opens straight away.")
READING_AGAIN_NOTICE = "Your AI model is reading the results again. This can take a minute or so."
EXPLAIN_NOTICE = "Your AI model is explaining this problem in plain words. This can take a minute or so."


def _render_reading(run):
    """The AI's reading if there is (or can be made) one; core's plain summary otherwise."""
    if run.get("status") == "refused":
        st.markdown(_plain(run.get("plain_summary", "")))
        return
    readings = st.session_state.setdefault(READINGS_KEY, {})
    reading = run.get("explanation") or readings.get(run["id"])
    if reading is None:
        with _asking_ai("Reading the results…", READING_NOTICE):
            ok, result = _send("POST", f"{_run_path(run['app_id'], run['id'])}/explain", {}, timeout=EXPLAIN_TIMEOUT)
        reading = result if ok else {"error": " ".join(result)}
        readings[run["id"]] = reading
    if reading.get("text"):
        _render_ai_html(reading["text"])   # with "Paste into your AI agent to fix" as a copy block
        by = f"Written by {reading.get('llm_label') or 'your AI model'}"
        if reading.get("created_at"):
            by += f" on {_list_when(reading['created_at'])}"
        cap_col, again_col = st.columns([4, 1], vertical_alignment="center")
        with cap_col:
            st.caption(escape_markdown(by) + ". It can be wrong: check what it says against the findings.")
        with again_col:
            again = st.button("↻ Ask again", key=f"my_apps_again_{run['id']}")
        if again:
            # Outside the narrow column, so the notice has room to be read.
            with _asking_ai("Reading the results…", READING_AGAIN_NOTICE):
                ok, result = _send("POST", f"{_run_path(run['app_id'], run['id'])}/explain", {"again": True},
                                   timeout=EXPLAIN_TIMEOUT)
            # The new reading is saved with the run, so the dialog's next fetch shows it.
            readings[run["id"]] = result if ok else {"error": " ".join(result)}
            st.rerun(scope="fragment")
        return
    # No model, or it failed: core's own plain summary, then why there's no fuller one.
    st.markdown(_plain(run.get("plain_summary", "")))
    st.caption(escape_markdown(reading.get("error") or ""))
    if st.button("↻ Try again", key=f"my_apps_retry_reading_{run['id']}"):
        readings.pop(run["id"], None)
        st.rerun(scope="fragment")


def _render_findings(run, row):
    findings = run.get("findings") or []
    explanations = st.session_state.setdefault(FINDING_KEY, {})
    for group in ("serious", "worth_fixing", "minor"):
        in_group = [f for f in findings if SEVERITY_GROUP.get(f.get("severity")) == group]
        if not in_group:
            continue
        st.markdown(f"**{GROUP_BADGE[group]} {GROUP_TITLES[group]} ({len(in_group)})**")
        for f in in_group:
            label = f"{'🆕 ' if f.get('new') else ''}{escape_markdown(f.get('title', ''))}"
            with st.expander(label):
                if f.get("location"):
                    st.markdown("**Where**")
                    st.text(f["location"])
                if f.get("fix"):
                    st.markdown("**What to do**")
                    st.text(f["fix"])
                cache_key = f"{run['id']}:{f['fingerprint']}"
                explained = explanations.get(cache_key)
                button_col, link_col = st.columns([1, 1])
                with button_col:
                    explain = st.button("💡 Explain this", key=f"my_apps_explain_{cache_key}")
                with link_col:
                    reference = f.get("reference_url") or ""
                    if reference.startswith("https://"):
                        st.link_button("Read more", reference)
                if explain:
                    with _asking_ai("Explaining…", EXPLAIN_NOTICE):
                        ok, result = _send("POST", f"{_run_path(run['app_id'], run['id'])}/findings/"
                                                   f"{quote(f['fingerprint'], safe='')}/explain", {},
                                           timeout=EXPLAIN_TIMEOUT)
                    explanations[cache_key] = result if ok else {"error": " ".join(result)}
                    explained = explanations[cache_key]
                if explained:
                    _render_finding_explanation(explained)
                if f.get("rule_id"):
                    st.caption(f"Rule: {escape_markdown(f['rule_id'])}")
    if run.get("truncated"):
        st.caption("Showing the first 500 things found.")


_PRE = re.compile(r"<pre[^>]*>(.*?)</pre>", re.IGNORECASE | re.DOTALL)


def _render_finding_explanation(explained):
    if explained.get("error"):
        st.warning(escape_markdown(explained["error"]))
        return
    _render_ai_html(explained.get("text") or "")


def _render_ai_html(text: str) -> None:
    """An AI reading (What happened, Explain this): the HTML sanitised, and each <pre>
    paste-ready prompt as plain text with a copy button, never rendered. A prompt sits
    where the model put it, so it stays under its own heading."""
    parts = _PRE.split(text)   # one capture group: [html, prompt, html, prompt, ..., html]
    for i, part in enumerate(parts):
        if i % 2:
            st.code(html.unescape(re.sub(r"<[^>]+>", "", part)).strip(), language=None)
        elif part.strip():
            st.markdown(sanitize_generated_html(part), unsafe_allow_html=True)


def _render_technical(run):
    steps = run.get("steps") or []
    if steps:
        st.markdown("**Steps**")
        st.text("\n".join(f"{'⏳' if s.get('current') else '✓'} {s.get('label', '')} "
                          f"({_seconds(s.get('seconds'))})" for s in steps))
    facts = []
    if run.get("duration_seconds") is not None:
        facts.append(f"Took {_seconds(run['duration_seconds'])}")
    if run.get("scanner_version"):
        facts.append(f"Version {run['scanner_version']}")
    facts.append(f"Started {'by its schedule' if run.get('trigger') == 'schedule' else 'by you'}")
    facts.append(f"Status: {run.get('status', '')}")
    st.caption(escape_markdown(" · ".join(facts)))
    if run.get("message"):
        st.caption(f"Message from the check: {escape_markdown(run['message'])}")
    if run.get("has_output"):
        show = st.toggle("Show the scanner's own output", value=run.get("status") == "failed",
                         key=f"my_apps_output_{run['id']}")
        if show:
            output = _get(f"{_run_path(run['app_id'], run['id'])}/output", quiet=True) or {}
            if output.get("cut") or run.get("output_cut"):
                st.caption("Output was cut to the last 64 KB.")
            st.code(output.get("text") or "(empty)", language=None)
    else:
        st.caption("The check didn't send any output.")
    st.caption(f"Run id (for support): {escape_markdown(run['id'])}")


def _seconds(value):
    if value is None:
        return "?"
    value = int(value)
    if value < 60:
        return f"{value} s"
    minutes, secs = divmod(value, 60)
    return f"{minutes} min {secs} s" if minutes < 10 and secs else f"{minutes} min"


def _render_earlier_runs(run, row, board):
    data = _get(f"/api/v2/apps/{board['app']['id']}/runs?scanner={quote(run.get('scanner', ''), safe='')}", quiet=True)
    runs = (data or {}).get("runs") or []
    if len(runs) < 2:
        return
    labels = {r["id"]: r.get("label") or _history_label(r) for r in runs}
    ids = list(labels)
    chosen = st.selectbox("Earlier runs", ids, index=ids.index(run["id"]) if run["id"] in ids else 0,
                          format_func=labels.get, key=f"my_apps_history_{run['id']}")
    if chosen != run["id"]:
        # A full rerun reopens the dialog on the chosen run (its title has to change).
        st.session_state[VIEW_KEY] = chosen
        st.rerun(scope="app")


def _history_label(run):
    status = run.get("status")
    words = {"queued": "⏳ waiting", "running": "⏳ running", "failed": "⚠️ couldn't finish",
             "refused": "⚠️ didn't start", "skipped": "⏭️ skipped", "cancelled": "⏹️ stopped"}
    if status == "succeeded":
        summary = run.get("summary") or {}
        counts = {g: 0 for g in GROUP_TITLES}
        for severity, n in summary.items():
            if severity in SEVERITY_GROUP:
                counts[SEVERITY_GROUP[severity]] += int(n or 0)
        found = [f"{GROUP_BADGE[g]} {counts[g]} {GROUP_TITLES[g].lower()}" for g in GROUP_TITLES if counts[g]]
        outcome = " · ".join(found) or "✅ no problems found"
    else:
        outcome = words.get(status, status or "")
    scheduled = " (scheduled)" if run.get("trigger") == "schedule" else ""
    return f"{_list_when(run.get('created_at'))}{scheduled} · {outcome}"


# ---- one app ---------------------------------------------------------------------------

def _render_app(app_id):
    if st.button("← All apps", key="my_apps_back"):
        for key in ("selected_app", VIEW_KEY, SETTINGS_KEY, EDIT_KEY, LIVE_KEY):
            st.session_state.pop(key, None)
        st.rerun()

    if st.session_state.get(EDIT_KEY):
        app = _get(f"/api/v2/apps/{app_id}")
        if app is None:
            st.session_state.pop(EDIT_KEY, None)
            st.info("That app no longer exists.")
            return
        _render_edit(app)
        return

    def body():
        board = _get(f"/api/v2/apps/{app_id}/board")
        if board is None:
            return None
        _render_card(board)
        _render_board(board)
        _render_more(board)
        return board

    # While a check is waiting or running, the board refreshes every 5 s, and stops (with
    # one full redraw, so the sidebar badge updates too) once none is.
    if st.session_state.get(LIVE_KEY):
        @st.fragment(run_every=5)
        def live():
            board = body()
            if board is not None and not board.get("active"):
                st.session_state.pop(LIVE_KEY, None)
                invalidate_sidebar_apps()
                st.rerun(scope="app")
            st.session_state.my_apps_last_board = board
        live()
    else:
        board = body()
        if board is None:
            st.info("That app no longer exists.")
            st.session_state.pop("selected_app", None)
            return
        st.session_state.my_apps_last_board = board
        if board.get("active"):
            st.session_state[LIVE_KEY] = True
            st.rerun()

    # Dialogs, from the main script only (see the module docstring).
    board = st.session_state.get("my_apps_last_board") or {}
    if st.session_state.get(VIEW_KEY) and board:
        _open_run_view(st.session_state[VIEW_KEY], board)
    elif st.session_state.get(SETTINGS_KEY) and board:
        row = next((r for r in board.get("rows") or [] if r["id"] == st.session_state[SETTINGS_KEY]), None)
        if row is None:
            st.session_state.pop(SETTINGS_KEY, None)
        else:
            _open_settings(board["app"], row)
    _flash()  # messages set by actions inside the live board, shown on the next full run


def _flash():
    message = st.session_state.pop("my_apps_flash", None)
    if message:
        st.success(escape_markdown(message))
    warning = st.session_state.pop("my_apps_flash_warning", None)
    if warning:
        st.warning(escape_markdown(warning))


def my_apps_page():
    if not st.session_state.get("authenticated"):
        st.warning("Please log in to see your apps.")
        return
    with title_with_help("my-apps"):
        st.title("🧩 My Apps")
    _flash()
    if st.session_state.get("my_apps_adding"):
        _render_new_app()
        return
    app_id = st.session_state.get("selected_app")
    if app_id:
        _render_app(app_id)
        return
    _render_list()


my_apps_page()
