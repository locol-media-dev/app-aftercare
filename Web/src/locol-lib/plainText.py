"""Show untrusted text through Streamlit's markdown elements as the literal text.

st.error, st.info, st.success and st.markdown all render markdown, which means a
plugin's rejection reason or hold message could otherwise draw links ([x](url)),
images, headings, emphasis, :emoji: shortcodes, :color[...] directives or $LaTeX$.
The BackEnd already reduces these strings to one bounded line (plain_text.py). This
module makes them display as typed. Never pair its output with unsafe_allow_html.

CommonMark lets a backslash escape any ASCII punctuation character, so escaping all
of them, rather than a hand-picked list, also covers Streamlit's own extensions
(":" for shortcodes and directives, "$" for math) without tracking their syntax.
"""

import re
import string

_PUNCTUATION = re.compile("([" + re.escape(string.punctuation) + "])")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def escape_markdown(text) -> str:
    """Return `text` as markdown that renders as exactly that text, on one line."""
    flat = _CONTROL.sub(" ", str(text)).strip()
    return _PUNCTUATION.sub(r"\\\1", flat)


def bullet_list(items) -> str:
    """A markdown bulleted list of untrusted strings, each escaped. Empty items dropped."""
    lines = [f"- {escape_markdown(item)}" for item in items if str(item).strip()]
    return "\n".join(lines)
