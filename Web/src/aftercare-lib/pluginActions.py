"""Buttons that plugins declare, shown beside Help on every screen (CORE-20).

A plugin's plugins.yaml entry can declare `ui_actions`: a label and a short form. BackEnd
owns that config, so this module asks it once per session
(GET /api/v2/plugin-ui/actions) which actions exist. It draws each one as a pill next to
the ❓ Help link. Clicking a pill opens an st.dialog with the declared fields, and Send
posts the values to BackEnd, which queues them for that plugin (CORE-21).

Core knows nothing about what an action is for, so every word on the pill and in the
dialog comes from the plugin. All of it is shown as plain text: markdown characters
are escaped (plainText.py, as for plugins' hold messages) and nothing goes through
unsafe_allow_html, so a plugin can't put markup into the app.

Why a dialog and not a page: a button click reruns the script in this same session, so
unsaved survey answers in st.session_state survive. Leaving the tab would lose them,
which is the same reason Help opens in its own window (helpLinks.py).

No plugins (the Compose edition), or none declaring actions: no pills, no change.
"""

import streamlit as st

from apiClient import AFTERCARE_API_URL, api_get, api_post
from plainText import escape_markdown as plain

CACHE_KEY = "plugin_actions_cache"
TOAST_KEY = "plugin_action_toast"
SEND_TIMEOUT_SECONDS = 10

LIMITED = "You've sent several of these recently. Please try again later."
UNAVAILABLE = "Couldn't send right now. What you typed is still here — try again in a minute."

_STYLE = """<style>
  div[class*="st-key-plugin_action_"] button {
    padding: 2px 12px;
    min-height: 0;
    border: 1px solid rgba(128, 128, 128, 0.45);
    border-radius: 999px;
    background: transparent;
    font-size: 0.9rem;
    white-space: nowrap;
  }
  div[class*="st-key-plugin_action_"] button:hover,
  div[class*="st-key-plugin_action_"] button:focus-visible { border-color: #ff4500; color: #ff4500; }
</style>"""


def load_actions() -> list:
    """The declared actions, fetched once per login. [] when logged out or on any failure.

    Cached against the session's token, so logging in as someone else, or again after a
    restart of BackEnd, fetches afresh. A failure is cached too: a missing button is
    better than a slow page on every rerun.
    """
    token = st.session_state.get("jwt_token")
    if not st.session_state.get("authenticated") or not token:
        return []
    cached = st.session_state.get(CACHE_KEY)
    if cached and cached[0] == token:
        return cached[1]
    actions = []
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/plugin-ui/actions", timeout=5)
        if response.status_code == 200:
            actions = response.json().get("actions", [])
    except Exception as e:
        print(f"[WARN] plugin actions unavailable: {type(e).__name__}")
    st.session_state[CACHE_KEY] = (token, actions)
    return actions


def _widget_key(action: dict, field: dict) -> str:
    return f"plugin_action_input_{action['plugin']}_{action['id']}_{field['name']}"


def _check(action: dict, values: dict) -> list:
    """The same rules BackEnd applies, so most mistakes are caught without a round trip."""
    problems = []
    for field in action["fields"]:
        value = values.get(field["name"])
        if field["type"] == "text":
            text = (value or "").strip()
            if field["required"] and not text:
                problems.append(f"{field['label']} is required.")
            elif text and len(text) < field["min_length"]:
                problems.append(f"{field['label']} needs at least {field['min_length']} characters "
                                f"(you have {len(text)}).")
        elif field["required"] and not value:
            problems.append(f"{field['label']} is required.")
    return problems


def _send(action: dict, topic: str, values: dict):
    """Post the values. Returns (confirmation text, None) or (None, [problems])."""
    url = f"{AFTERCARE_API_URL}/api/v2/plugin-ui/actions/{action['plugin']}/{action['id']}"
    try:
        response = api_post(url, json={"screen": topic, "values": values}, timeout=SEND_TIMEOUT_SECONDS)
    except Exception:
        return None, [UNAVAILABLE]
    if response.status_code == 200:
        return response.json().get("message") or "Sent.", None
    if response.status_code == 429:
        return None, [LIMITED]
    if response.status_code == 422:
        try:
            problems = response.json()["detail"]["problems"]
            if isinstance(problems, list) and problems:
                return None, [str(p) for p in problems]
        except (ValueError, KeyError, TypeError):
            pass
    return None, [UNAVAILABLE]


def _open_dialog(action: dict, topic: str) -> None:
    # st.dialog takes its title when it decorates, so the dialog is decorated per action,
    # at the moment it opens.
    st.dialog(plain(action["title"]))(_dialog_body)(action, topic)


def _dialog_body(action: dict, topic: str):
    if action.get("intro"):
        st.markdown(plain(action["intro"]))

    values = {}
    for field in action["fields"]:
        key = _widget_key(action, field)
        label = plain(field["label"])
        if field["type"] == "choice":
            options = [o["value"] for o in field["options"]]
            labels = {o["value"]: o["label"] for o in field["options"]}
            default = field.get("default")
            values[field["name"]] = st.radio(
                label, options, index=options.index(default) if default in options else 0,
                format_func=lambda v, labels=labels: plain(labels[v]), key=key, horizontal=True)
        else:
            widget = st.text_area if field.get("multiline") else st.text_input
            values[field["name"]] = widget(label, value=field.get("default") or "",
                                           max_chars=field["max_length"], key=key)

    if action.get("note"):
        st.caption(plain(action["note"]))

    send_col, cancel_col = st.columns(2)
    if cancel_col.button("Cancel", key=f"plugin_action_cancel_{action['plugin']}_{action['id']}",
                         use_container_width=True):
        st.rerun()
    if send_col.button("Send", type="primary", key=f"plugin_action_send_{action['plugin']}_{action['id']}",
                       use_container_width=True):
        problems = _check(action, values)
        if not problems:
            confirmation, problems = _send(action, topic, values)
        if problems:
            for problem in problems:
                st.error(plain(problem))
            return
        for field in action["fields"]:
            st.session_state.pop(_widget_key(action, field), None)
        st.session_state[TOAST_KEY] = confirmation
        st.rerun()


def action_buttons(topic: str, align: str = "right") -> None:
    """One pill per declared action. `topic` is the screen's Help topic key, or "sidebar".

    Sent with each submission so the plugin knows which screen it came from.
    """
    actions = load_actions()
    toast = st.session_state.pop(TOAST_KEY, None)
    if toast:
        st.toast(plain(toast), icon="✅")
    if not actions:
        return
    st.markdown(_STYLE, unsafe_allow_html=True)    # constant CSS; no plugin text in it
    for action in actions:
        clicked = st.button(plain(action["label"]), key=f"plugin_action_{action['plugin']}_{action['id']}_{topic}",
                            use_container_width=(align == "left"))
        if clicked:
            _open_dialog(action, topic)
