# folderPicker.py - 📁 Browse… for the App survey's folder path (CORE-70)
#
# Library module, not a Streamlit page. A browser can't give a page the full path of a
# folder the user picks (that's a browser safety rule), and App Aftercare runs in
# containers that can't see the owner's disk anyway. The app-scanner plugin can see the
# folders the owner allowed for code scans, so BackEnd asks it (GET /api/v2/app-folders,
# the scanner.folders call) and this dialog walks what it lists. Only folders a scan
# can reach are offered, so a picked folder is one the scanners can use.
#
# Folder names come from a plugin and from the owner's disk: untrusted text, escaped
# before Streamlit renders it as markdown.
#
# The dialog is a fragment: clicking a folder reruns only the dialog. Choosing one
# parks the path (questionForm.pick) and reruns the whole app, which closes the dialog
# and fills the field.

import requests
import streamlit as st

from apiClient import AFTERCARE_API_URL, api_get, get_api_headers
from plainText import escape_markdown
from questionForm import pick

STATE_KEY = "my_apps_folder_picker"   # {"target": widget key, "path": shown folder or None}
TIMEOUT = 10
UNREACHABLE = "Couldn't reach App Aftercare. Try again in a moment."


def _fetch(path):
    """BackEnd's {folders, parent, truncated, message, available}. Never raises."""
    empty = {"folders": [], "parent": None, "truncated": False, "available": True}
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/app-folders", headers=get_api_headers(),
                           params={"path": path} if path else None, timeout=TIMEOUT)
    except requests.exceptions.RequestException:
        return {**empty, "message": UNREACHABLE}
    if response.status_code == 429:
        return {**empty, "message": "That's a lot of browsing. Wait a minute, then try again."}
    if response.status_code != 200:
        return {**empty, "message": "Couldn't list folders. Type the folder's full path instead."}
    return response.json()


def _go(path):
    st.session_state[STATE_KEY]["path"] = path
    st.rerun(scope="fragment")


@st.dialog("📁 Choose the app's folder", width="large")
def _dialog():
    state = st.session_state.get(STATE_KEY)
    if not state:
        return
    path = state.get("path")
    data = _fetch(path)

    if path:
        st.caption("You're in")
        st.code(path, language=None)
    else:
        st.caption("These are the folders your scanner set-up lets App Aftercare read. "
                   "Open one to find your app's folder.")
    if data.get("message"):
        st.info(escape_markdown(data["message"]))

    if not data.get("available", True):
        if st.button("Close", key="folder_picker_close"):
            st.session_state.pop(STATE_KEY, None)
            st.rerun()
        return

    nav = st.columns([2, 2, 1])
    with nav[0]:
        if path:
            parent = data.get("parent")
            if st.button("⬆️ Up" if parent else "⬆️ All allowed folders", key="folder_picker_up",
                         use_container_width=True):
                _go(parent)
    with nav[1]:
        if path and st.button("✅ Use this folder", key="folder_picker_use", type="primary",
                              use_container_width=True):
            pick(state["target"], path)
            st.session_state.pop(STATE_KEY, None)
            st.rerun()
    with nav[2]:
        if st.button("Cancel", key="folder_picker_cancel", use_container_width=True):
            st.session_state.pop(STATE_KEY, None)
            st.rerun()

    folders = data.get("folders") or []
    if folders:
        with st.container(height=360):
            for index, folder in enumerate(folders):
                if st.button(f"📁 {escape_markdown(folder['name'])}", key=f"folder_picker_{index}",
                             use_container_width=True):
                    _go(folder["path"])
    elif path and not data.get("message"):
        st.caption("No folders inside this one.")
    if data.get("truncated"):
        st.caption("Only the first folders are listed. If yours isn't here, type its path in the field.")


def open_folder_picker(target_key, current):
    """questionForm's finder for `browse: folders`. Starts at the folder already typed,
    if any, otherwise at the allowed folders."""
    st.session_state[STATE_KEY] = {"target": target_key, "path": (current or "").strip() or None}
    _dialog()
