# myAppsClient.py - My Apps calls shared by the page and the sidebar (CORE-56, CORE-61)
#
# Library module, not a Streamlit page: no page code runs on import, so main.py can use
# it for the sidebar without re-running myApps.py (see the note at the top of main.py).

import requests
import streamlit as st

from apiClient import AFTERCARE_API_URL, api_get, get_api_headers

SIDEBAR_KEY = "sidebar_nav_apps"

SEVERITY_BADGE = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🔵", "info": "⚪", "clean": "✅"}
SEVERITY_LABEL = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low", "info": "Info"}
SEVERITIES = ("critical", "high", "medium", "low", "info")


def fetch_apps():
    """{available, apps} from BackEnd, or None when it can't be reached.

    My Apps' own routes answer 404 while it's off (GEN-API-008), so whether it's on
    comes from GET /api/v2/features first."""
    try:
        features = api_get(f"{AFTERCARE_API_URL}/api/v2/features", headers=get_api_headers(), timeout=10)
        if features.status_code != 200:
            return None
        if not features.json().get("app_health"):
            return {"available": False, "apps": []}
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/apps", headers=get_api_headers(), timeout=10)
    except requests.exceptions.RequestException:
        return None
    if response.status_code != 200:
        return None
    data = response.json()
    return {"available": True, "apps": data.get("apps") or []}


def sidebar_apps():
    """The cached {available, apps} for the sidebar. Fetched once per session; a failed
    fetch isn't cached, so the next rerun tries again."""
    if SIDEBAR_KEY not in st.session_state:
        state = fetch_apps()
        if state is None:
            return {"available": False, "apps": [], "failed": True}
        st.session_state[SIDEBAR_KEY] = state
    return st.session_state[SIDEBAR_KEY]


def invalidate_sidebar_apps():
    """After an app is added, edited or deleted, or a scan finished: refetch next render."""
    st.session_state.pop(SIDEBAR_KEY, None)


def app_badge(app) -> str:
    """The sidebar and list badge: worst open severity, ✅ when clean, nothing if never scanned."""
    return SEVERITY_BADGE.get(app.get("worst_open_severity") or "", "")


def open_app(app_id):
    """Select an app on the My Apps page (CORE-64: one page per app, no tabs). The caller
    switches page."""
    st.session_state.selected_app = app_id
    st.session_state.my_apps_adding = False
    for key in ("my_apps_view_run", "my_apps_settings", "my_apps_editing", "my_apps_board_live"):
        st.session_state.pop(key, None)
