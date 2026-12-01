# questionForm.py - render survey-style questions from BackEnd (CORE-56, CORE-57)
#
# Library module, not a Streamlit page. Renders the App survey's questions and scanner
# plugins' own option questions, which BackEnd hands over in one shape:
#
#   {id, question, help, type: text|long_text|select|multiselect, options, required, only_if}
#
# Why not survey.py's create_survey_page: that one is bound to streamlit_survey and the
# Business Survey's session state. These forms are plain widgets keyed per app (or per
# app and scanner), so switching apps never shows another app's answers.
#
# Question text and help come from YAML for the App survey, but from a *plugin* for a
# scanner's questions, so both are escaped: Streamlit renders widget labels and help as
# markdown.

import streamlit as st

from plainText import escape_markdown
from surveyRequired import REQUIRED_MARKER


def _shown(question, values) -> bool:
    cond = question.get("only_if")
    if not cond:
        return True
    actual, wanted = values.get(cond.get("field")), cond.get("value")
    return (actual in wanted) if isinstance(wanted, list) else (actual == wanted)


def render_questions(questions, saved, key_prefix, values=None):
    """Render `questions`, pre-filled from `saved`, and return the answers shown.

    `values` collects answers across several calls (the App survey's three pages), so a
    question on page 3 can depend on one on page 2. Questions whose condition isn't met
    aren't drawn and aren't returned.
    """
    values = {} if values is None else values
    saved = saved or {}
    for q in questions:
        if not _shown(q, values):
            continue
        qid, qtype = q["id"], q.get("type", "text")
        label = escape_markdown(q.get("question", qid)) + (REQUIRED_MARKER if q.get("required") else "")
        help_text = escape_markdown(q.get("help")) if q.get("help") else None
        key = f"{key_prefix}_{qid}"
        existing = saved.get(qid)
        options = list(q.get("options") or [])
        if qtype == "select" and options:
            index = options.index(existing) if existing in options else 0
            values[qid] = st.selectbox(label, options, index=index, key=key, help=help_text)
        elif qtype == "multiselect" and options:
            default = [v for v in (existing or []) if v in options] if isinstance(existing, list) else []
            values[qid] = st.multiselect(label, options, default=default, key=key, help=help_text)
        elif qtype == "long_text":
            values[qid] = st.text_area(label, value=existing or "", key=key, help=help_text)
        else:
            values[qid] = st.text_input(label, value=existing or "", key=key, help=help_text)
    return values
