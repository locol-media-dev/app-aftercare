"""Starring post ideas and jumping to one, shared by every screen that does it.

The idea cards (projectSurvey.py), the sidebar's 🔥 Hot List section (main.py) and the
Hot List screen (hotList.py, CORE-46) all star ideas and open them. They live here
rather than in projectSurvey.py because that module is a page: importing it from
another page would run it.
"""

import requests
from urllib.parse import quote
import streamlit as st

from apiClient import AFTERCARE_API_URL, api_put, get_api_headers
from projectState import select_project

STAR_HELP = "Star this idea to keep it in your working list"
UNSTAR_HELP = "Remove from your working list"
EDIT_IN_PROGRESS = "⚠️ Please save or cancel your idea edits before navigating."


def idea_edit_in_progress():
    """True only if the user is genuinely mid-edit (clicked "Edit" and hasn't saved/cancelled)."""
    return st.session_state.get("manual_edit_idea_id") is not None


def invalidate_sidebar_ideas(project_id, expand=False):
    """Force the sidebar nav to re-fetch this project's ideas on the next render.

    The sidebar renders its 💡 entries from project_brainstorm_ideas via a
    per-project cache (see render_campaign_projects_nav in main.py), so any
    write to that table has to drop the cached copy or the nav goes stale.
    """
    st.session_state.setdefault("sidebar_nav_ideas_cache", {}).pop(project_id, None)
    # The Hot List section lists starred ideas from every project, so any idea write -
    # a star, a delete, a regenerate - can change it (CORE-44).
    st.session_state.pop("sidebar_nav_working_items", None)
    if expand:
        st.session_state.nav_expanded_project = project_id


def set_idea_star(project_id, idea_id, starred):
    """Star or unstar one idea. Returns (outcome, starred_now, message).

    outcome is "ok", "gone" (404: the idea was deleted, perhaps in another tab or over
    MCP) or "error", with a message for the user when it isn't "ok". The caller decides
    where to show it. Doesn't rerun: callers that keep a local copy update it first.
    """
    try:
        response = api_put(
            f"{AFTERCARE_API_URL}/api/v2/projects/{quote(project_id, safe='')}/ideas/{quote(idea_id, safe='')}/star",
            json={"starred": bool(starred)},
            headers=get_api_headers(),
            timeout=10,
        )
    except requests.exceptions.RequestException:
        return "error", None, "Couldn't update the star. Check your connection and try again."
    if response.status_code == 404:
        invalidate_sidebar_ideas(project_id)
        return "gone", None, "That idea no longer exists."
    if response.status_code != 200:
        return "error", None, "Couldn't update the star. Reload the page and try again."
    invalidate_sidebar_ideas(project_id)
    return "ok", bool(response.json().get("starred")), None


def open_idea(project_id, project_name, idea_id, already_on_project_page=False):
    """Open Campaign Projects at one idea, from anywhere.

    Blocked, with the usual warning, while an idea edit is open: switching would throw
    the edit away.
    """
    if idea_edit_in_progress():
        st.warning(EDIT_IN_PROGRESS)
        return
    already_here = already_on_project_page and st.session_state.get("selected_project") == project_id
    if st.session_state.get("selected_project") != project_id:
        select_project(project_id, project_name or project_id)
    st.session_state.navigate_to_idea = idea_id
    st.session_state.current_page = "campaign_insights"
    if already_here:
        st.rerun()
    else:
        st.switch_page("aftercare-lib/projectSurvey.py")
