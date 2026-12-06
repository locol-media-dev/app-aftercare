"""Clearing a signed-in session, from anywhere in the app.

Lives in aftercare-lib rather than main.py so apiClient.py can sign a user out when
BackEnd refuses their token mid-session (403 account_on_hold), without importing a
page module. main.py's Logout button uses the same function, so both paths clear
exactly the same state.
"""

import streamlit as st

# Per-user data cached in the session. Cleared when a different user signs in, and on
# sign-out.
USER_CONTEXT_KEYS = [
    # Business survey context
    'survey_data', 'survey_completed', 'business_survey_current_page',
    'content_ideas', 'llm_response', 'llm_loading', 'business_survey_loaded',
    # Project survey context
    'dropdown_list', 'selected_project', 'strategic_survey_data',
    'strategic_survey_completed', 'current_strategic_page', 'strategic_insights',
    'brainstorming_data', 'strategic_llm_loading', 'questions_config',
    'show_create_project', 'available_question_sets',
    # Sidebar caches (main.py). They hold project names and starred idea titles, so
    # leaving them would show one user's titles to the next person to log in in the
    # same tab (CORE-47).
    'sidebar_nav_projects', 'sidebar_nav_ideas_cache', 'sidebar_nav_working_items',
    'nav_expanded_project',
    # My Apps (CORE-56, CORE-61): app names and the selected app.
    'sidebar_nav_apps', 'selected_app', 'my_apps_adding', 'my_apps_survey',
    # The app page (CORE-64). The readings and explanations hold text about the user's
    # app, so they go at logout like everything else here.
    'my_apps_view_run', 'my_apps_settings', 'my_apps_editing', 'my_apps_board_live',
    'my_apps_last_board', 'my_apps_readings', 'my_apps_finding_explanations', 'my_apps_board_filter',
    # 📁 Browse… (CORE-70): where the folder finder is, a path on the owner's computer.
    'my_apps_folder_picker',
    # Where to land after logging in, until home_page() acts on it (CORE-47).
    '_start_page_pending',
]

# Shown once on the login form after a forced sign-out.
NOTICE_KEY = "_auth_notice"


def clear_user_context():
    """Clear all user-specific session state when a different user signs in"""
    for key in USER_CONTEXT_KEYS:
        if key in st.session_state:
            del st.session_state[key]


def sign_out(notice=None):
    """Forget the signed-in user. `notice` (core text, not plugin text) shows on the login form."""
    clear_user_context()
    st.session_state.authenticated = False
    st.session_state.user_id = None
    st.session_state.jwt_token = None
    st.session_state.username = None
    if notice:
        st.session_state[NOTICE_KEY] = notice
