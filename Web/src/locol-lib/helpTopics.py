"""Help topics: the sections of the help page that Help buttons open (CORE-18).

Each key is an anchor id in docs/how-to-use.md (an `<a id="..."></a>` line), which
scripts/generate_help_page.py carries into BackEnd/help/index.html. The value says
which screen links to it.

Pure data with no imports on purpose: BackEnd/tests/test_help_page.py loads this file
by path, without Streamlit, and fails if a topic here is missing from the help page or
a help_button() call names a topic that isn't here. A new screen adds a topic here and
an anchor in the guide, then regenerates the page.
"""

HELP_TOPICS = {
    "getting-started": "Login / Register tabs",
    "links-in-emails": "The 'You opened a link from an email' prompt and other auth notices",
    "home": "Home, logged in (Your workflow)",
    "find-your-voice": "Find your voice",
    "business-survey": "Business Survey, a page the guide has no section of its own for",
    "business-survey-page-1": "Business Survey, page 1",
    "business-survey-page-2": "Business Survey, page 2",
    "business-survey-page-3": "Business Survey, page 3",
    "business-survey-page-4": "Business Survey, page 4",
    "story-ideas": "Business Survey, the story ideas section on page 4",
    "project-create": "Campaign Projects, project selector and Create New Project",
    "project-survey": "Campaign Projects, the project survey",
    "post-ideas": "Campaign Projects, the insights page",
    "generating-content": "Campaign Projects, the Generate Content section",
    "hot-list": "Hot List",
    "settings": "Config Manager",
    "content-editor": "Content Editor (FrontEnd/src/index.html links here directly)",
    "my-apps": "My Apps: the app page, its checks and what happened (CORE-56, CORE-64)",
}

# Where the sidebar's Help entry lands: the guide's own table of contents.
CONTENTS = "table-of-contents"
