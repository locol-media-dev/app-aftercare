"""Help buttons: open the user guide at the right section, in a separate window (CORE-18).

The guide is the static page BackEnd serves at /www/help/ (CORE-17). Help must never
open in the app's own tab: navigating away ends the Streamlit session, and with it any
survey answers not yet saved and everything the insights page keeps in session state.

So the link names a window, target="aftercare-help". The first click opens a new tab or
window (the browser's choice); later clicks, from any screen or from the Content
Editor, send that same window to the new section instead of piling up tabs.

Two Streamlit details this depends on, checked against the bundled frontend of
Streamlit 1.49.1 (re-check when upgrading):
  - st.markdown(..., unsafe_allow_html=True) keeps an <a>'s own target and rel, and
    only fills in target="_blank" rel="noopener noreferrer" when they are missing.
  - st.html and st.link_button can't be used: st.html's sanitiser drops every target
    except _blank, and st.link_button always opens a fresh tab.
rel is set to "help" (the standard link type for exactly this) rather than left out,
because Streamlit's default includes noopener, and a window opened without an opener
may not be found again by name. Leaving the opener in place is safe: the help
page is our own static file and its CSP allows no scripts.
"""

import html
from contextlib import contextmanager

import streamlit as st

from apiClient import AFTERCARE_WWW_URL
from helpTopics import CONTENTS, HELP_TOPICS
from pluginActions import action_buttons, load_actions

HELP_WINDOW = "aftercare-help"
HELP_LABEL = "Help (opens in a separate window)"

_STYLE = """<style>
  .aftercare-help-right { text-align: right; }
  .aftercare-help-left { text-align: left; }
  .aftercare-help a {
    display: inline-block;
    padding: 2px 12px;
    border: 1px solid rgba(128, 128, 128, 0.45);
    border-radius: 999px;
    color: inherit;
    font-size: 0.9rem;
    text-decoration: none;
    white-space: nowrap;
  }
  .aftercare-help a:hover, .aftercare-help a:focus-visible { border-color: #ff4500; color: #ff4500; }
</style>"""


def help_url(topic=None):
    """The help page URL for a topic, or its table of contents when topic is None.

    The JWT never goes here: the guide needs no login, and a token in the URL would end
    up in the help window's history.
    """
    if topic is None:
        anchor = CONTENTS
    elif topic in HELP_TOPICS:
        anchor = topic
    else:
        raise KeyError(f"Unknown help topic {topic!r}; add it to helpTopics.py and the guide")
    return f"{AFTERCARE_WWW_URL}/www/help/index.html#{anchor}"


def help_button(topic=None, label="❓ Help", align="right"):
    """A Help link opening the guide at `topic` in the shared help window.

    Right-aligned on a screen (top right of its title row); the sidebar passes "left".
    """
    st.markdown(
        f'{_STYLE}<div class="aftercare-help aftercare-help-{align}"><a href="{html.escape(help_url(topic))}" '
        f'target="{HELP_WINDOW}" rel="help" aria-label="{HELP_LABEL}" title="{HELP_LABEL}">'
        f"{html.escape(label)}</a></div>",
        unsafe_allow_html=True,
    )


@contextmanager
def title_with_help(topic):
    """Put a heading on the left and a Help link at the top right of the same row.

        with title_with_help("settings"):
            st.title("⚙️ Configuration Manager")

    Buttons that plugins declare (CORE-20, pluginActions.py) sit just left of Help, in a
    column of their own. With none, the row is exactly the two columns it always was.
    """
    actions = load_actions()
    widths = [6, 1.4 * len(actions), 1] if actions else [6, 1]
    columns = st.columns(widths, vertical_alignment="center")
    title_col, help_col = columns[0], columns[-1]
    if actions:
        with columns[1]:
            action_buttons(topic)
    with help_col:
        help_button(topic)
    with title_col:
        yield
