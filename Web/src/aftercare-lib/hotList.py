"""🔥 Hot List: the ideas I've starred and the ones I worked on last (CORE-46, CORE-47).

The same two lists "Catch me up" hands an assistant over MCP: both read
GET /api/v2/working-list with no recent, so they can't drift apart. Read fresh on
every render (no session cache), so a star set over MCP or in another tab is here on
the next rerun.

Rows are plain st.columns rather than a dataframe: every action - star, Open, the
editor link - is then a real keyed button in the row, the same as on the idea cards.
The lists are small (at most 50 starred, 20 recent).
"""

from datetime import datetime

import requests
import streamlit as st

from apiClient import AFTERCARE_API_URL, AFTERCARE_WWW_URL, api_get, api_put, get_api_headers
from helpLinks import title_with_help
from ideaStars import STAR_HELP, UNSTAR_HELP, idea_edit_in_progress, open_idea, set_idea_star, EDIT_IN_PROGRESS
from plainText import escape_markdown

COLUMNS = [0.06, 0.34, 0.2, 0.12, 0.06, 0.12, 0.1]
HEADERS = ["", "Idea", "Project", "Channel", "Draft", "Last worked on", ""]


def _fetch_working_items():
    """{starred, recent, truncated}, or None when it can't be loaded."""
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/working-list", headers=get_api_headers(), timeout=10)
    except requests.exceptions.RequestException:
        return None
    if response.status_code != 200:
        return None
    return response.json()


def _fetch_start_page():
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/account/start-page", headers=get_api_headers(), timeout=5)
        if response.status_code == 200:
            return response.json().get("start_page", "home")
    except requests.exceptions.RequestException:
        pass
    return None


def _save_start_page():
    """on_change of the toggle: save at once, or put the toggle back and say so."""
    wanted = "hot_list" if st.session_state.get("hot_list_start_page") else "home"
    try:
        response = api_put(f"{AFTERCARE_API_URL}/api/v2/account/start-page", json={"start_page": wanted},
                           headers=get_api_headers(), timeout=5)
        ok = response.status_code == 200
    except requests.exceptions.RequestException:
        ok = False
    if ok:
        st.toast("The Hot List will open when you log in." if wanted == "hot_list"
                 else "Home will open when you log in.")
    else:
        st.session_state.hot_list_start_page = wanted != "hot_list"
        st.session_state["_hot_list_start_page_error"] = True


def _when(value):
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).strftime("%d %b %Y, %H:%M")
    except ValueError:
        return value


def _editor_url(project_id, idea_id):
    # The token rides in the URL fragment, never the query string - see the idea card
    # in projectSurvey.py for why.
    jwt_token = st.session_state.get("jwt_token", "")
    return f"{AFTERCARE_WWW_URL}/www/index.html?project_id={project_id}&item_id={idea_id}#jwt={jwt_token}"


def _toggle(item, starred_now):
    if idea_edit_in_progress():
        st.warning(EDIT_IN_PROGRESS)
        return
    outcome, _, message = set_idea_star(item["project_id"], item["idea_id"], not starred_now)
    # Rerun either way: "ok" and "gone" both change the lists, and the message shows at
    # the top of the screen rather than squeezed into the star column.
    if outcome != "ok":
        st.session_state["_hot_list_notice"] = (outcome, message)
    st.rerun()


def _render_table(items, starred, table):
    """One table. Keys are hot_<table>_<action>_<project>_<idea>, which is what the QA
    page object (QualityAssurance/pages/hot_list_page.py) finds rows by."""
    header = st.columns(COLUMNS, vertical_alignment="center")
    for col, label in zip(header, HEADERS):
        if label:
            col.caption(label)

    for item in items:
        pid, idea_id = item["project_id"], item["idea_id"]
        star_col, title_col, project_col, channel_col, draft_col, when_col, open_col = st.columns(
            COLUMNS, vertical_alignment="center")
        with star_col:
            if st.button("⭐" if starred else "☆", key=f"hot_{table}_star_{pid}_{idea_id}",
                         help=UNSTAR_HELP if starred else STAR_HELP):
                _toggle(item, starred)
        # Titles and names are written by the user or the model: escaped, never HTML.
        title_col.markdown(f"**{escape_markdown(item.get('title') or 'Untitled idea')}**")
        project_col.markdown(escape_markdown(item.get("project_name") or ""))
        channel_col.markdown(escape_markdown(item.get("platform") or ""))
        draft_col.markdown("✅" if item.get("has_draft") else "")
        when_col.markdown(_when(item.get("last_activity_at")))
        with open_col:
            if st.button("Open", key=f"hot_{table}_open_{pid}_{idea_id}",
                         help="Open this idea in Campaign Projects",
                         use_container_width=True):
                open_idea(pid, item.get("project_name"), idea_id)
            if item.get("has_draft"):
                st.link_button("📝 Editor", url=_editor_url(pid, idea_id),
                               help="Open in Content Editor", use_container_width=True)


def hot_list_page():
    with title_with_help("hot-list"):
        st.title("🔥 Hot List")

    # The start-page choice (CORE-47). Read from BackEnd when the page opens, then kept
    # by the widget; a failed read shows the toggle off and disabled rather than guess.
    if "hot_list_start_page" not in st.session_state:
        start_page = _fetch_start_page()
        if start_page is not None:
            st.session_state.hot_list_start_page = start_page == "hot_list"
    toggle_col, refresh_col = st.columns([5, 1], vertical_alignment="center")
    with toggle_col:
        st.toggle("Open the Hot List when I log in", key="hot_list_start_page",
                  on_change=_save_start_page,
                  disabled="hot_list_start_page" not in st.session_state)
    with refresh_col:
        if st.button("🔄 Refresh", key="hot_list_refresh", help="Reload the lists",
                     use_container_width=True):
            st.rerun()
    if st.session_state.pop("_hot_list_start_page_error", False):
        st.error("Couldn't save your start page. Try again in a moment.")

    notice = st.session_state.pop("_hot_list_notice", None)
    if notice:
        outcome, message = notice
        (st.info if outcome == "gone" else st.error)(message)

    working = _fetch_working_items()
    if working is None:
        st.error("Couldn't load your Hot List. Try again in a moment.")
        if st.button("🔄 Retry", key="hot_list_retry"):
            st.rerun()
        return

    starred, recent = working.get("starred", []), working.get("recent", [])

    st.subheader("⭐ Starred")
    if starred:
        _render_table(starred, True, "starred")
        if working.get("truncated"):
            st.caption(f"Showing your {len(starred)} most recently starred ideas.")
    else:
        st.info("Nothing starred yet. Star an idea (☆) here or on its card in Campaign "
                "Projects to keep it in your working list.")

    st.subheader("🕒 Recently worked on")
    if recent:
        _render_table(recent, False, "recent")
    else:
        st.info("No drafts yet. Ideas show up here once you generate or edit a draft.")

    if not starred and not recent:
        if st.button("🎯 Go to Campaign Projects", key="hot_list_go_projects"):
            st.switch_page("aftercare-lib/projectSurvey.py")


hot_list_page()
