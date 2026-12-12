# main.py - Main application file
import streamlit as st
from streamlit_survey import StreamlitSurvey
import json
import os
from datetime import datetime
import time
import requests
import yaml
from apiClient import api_get, api_patch, api_post
from apiClient import (
    AFTERCARE_API_URL,
    AFTERCARE_WWW_URL,
    LLM_REQUEST_TIMEOUT,
    LLM_TIMEOUT_DESCRIPTION,
    get_api_headers,
)
from surveyPages import (
    load_business_survey_questions,
    load_business_survey_page_configs,
    get_business_survey_pages,
    canonicalize_option,
)
from helpLinks import title_with_help
from helpTopics import HELP_TOPICS
from surveyRequired import (
    missing_message,
    missing_required,
    page_legend,
    question_label,
)

st.markdown("---")
# Custom CSS
st.markdown("""
<style>
    .main-header {
        font-size: 2.5rem;
        color: #1f77b4;
        text-align: center;
        margin-bottom: 2rem;
    }
    .section-header {
        font-size: 1.5rem;
        color: #2c3e50;
        margin-top: 2rem;
        margin-bottom: 1rem;
        border-bottom: 2px solid #3498db;
        padding-bottom: 0.5rem;
    }
    .success-box {
        background-color: #d4edda;
        border: 1px solid #c3e6cb;
        border-radius: 0.375rem;
        padding: 1rem;
        margin: 1rem 0;
    }
    .info-box {
        background-color: #e7f3ff;
        border: 1px solid #b8daff;
        border-radius: 0.375rem;
        padding: 1rem;
        margin: 1rem 0;
    }
    .progress-text {
        text-align: center;
        font-size: 1.1rem;
        color: #2c3e50;
        margin: 1rem 0;
    }
</style>
""", unsafe_allow_html=True)

# Initialize session state
def init_session_state():
    if 'survey_data' not in st.session_state:
        st.session_state.survey_data = {}
    if 'survey_completed' not in st.session_state:
        st.session_state.survey_completed = False
    if 'business_survey_current_page' not in st.session_state:
        st.session_state.business_survey_current_page = 0
    if 'content_ideas' not in st.session_state:
        st.session_state.content_ideas = {}
    if 'llm_response' not in st.session_state:
        st.session_state.llm_response = None
    if 'llm_loading' not in st.session_state:
        st.session_state.llm_loading = False
    if 'stories_llm_loading' not in st.session_state:
        st.session_state.stories_llm_loading = False
    if 'stories_llm_response' not in st.session_state:
        st.session_state.stories_llm_response = None
    if 'story_ideas_loaded' not in st.session_state:
        st.session_state.story_ideas_loaded = False
    # Auto-load business survey data on first run
    if 'business_survey_loaded' not in st.session_state:
        st.session_state.business_survey_loaded = False

@st.cache_data
def get_existing_survey_value(field_key):
    """Get existing value from survey data"""
    # Check if survey_data exists and is not None
    if (hasattr(st.session_state, 'survey_data') and
        st.session_state.survey_data is not None and
        field_key in st.session_state.survey_data):
        field_data = st.session_state.survey_data[field_key]
        if isinstance(field_data, dict) and 'value' in field_data:
            return field_data['value']
        elif isinstance(field_data, (str, list)):
            return field_data
    return ""

def create_survey_page(survey, page_config):
    """Create a survey page with questions loaded from YAML config"""
    st.markdown(f'<h2 class="section-header">{page_config["title"]}</h2>', unsafe_allow_html=True)
    st.write(page_config["description"])

    st.caption(page_legend(page_config["questions"]))

    for field_key, field_def in page_config["questions"].items():
        # Handle conditional fields (e.g. industry_other only shows when industry == "Other")
        cond = field_def.get("conditional_on")
        if cond:
            current_val = (survey.data.get(cond["field"], {}).get("value")
                           or get_existing_survey_value(cond["field"]))
            # `value` may be a list of values (CORE-56); any of them shows the question.
            wanted = cond["value"]
            if (current_val not in wanted) if isinstance(wanted, list) else (current_val != wanted):
                continue

        q_text = question_label(field_def)
        help_text = field_def.get("help", "")
        q_type = field_def.get("type", "text_area")
        existing = get_existing_survey_value(field_key)

        if q_type == "text_input":
            survey.text_input(q_text, key=field_key, id=field_key, help=help_text, value=existing)
        elif q_type == "text_area":
            survey.text_area(q_text, key=field_key, id=field_key, help=help_text, value=existing)
        elif q_type == "selectbox":
            options = field_def.get("options", [])
            existing = canonicalize_option(existing, options)
            index = options.index(existing) if existing in options else 0
            survey.selectbox(q_text, key=field_key, id=field_key, options=options, index=index)
        elif q_type == "multiselect":
            options = field_def.get("options", [])
            existing = canonicalize_option(existing, options)
            if isinstance(existing, list):
                default = existing
            else:
                default = [existing] if existing and existing in options else []
            survey.multiselect(q_text, key=field_key, id=field_key, options=options, default=default)

def _problem_message(response):
    """The user-facing message of a BackEnd error (problem+json), else the status."""
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict) and detail.get("message"):
        return detail["message"]
    if isinstance(detail, str):
        return detail
    return f"HTTP {response.status_code}"


def get_saved_story_ideas():
    """The current story ideas (GET /api/v2/stories), or None when there are none."""
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/stories", headers=get_api_headers(), timeout=10)
        if response.status_code == 200:
            ideas = response.json().get("items", [])
            if ideas:
                return {"success": True, "data": {"story_ideas": ideas}, "message": "Story ideas loaded!"}
        return None
    except Exception:
        return None

def send_to_story_creation_llm(confirm_replace=False):
    """Generate story ideas from the saved business profile (POST /api/v2/stories:generate).

    BackEnd reads the profile itself; nothing about the survey is sent. With story ideas
    already there it answers 409 confirm_required and changes nothing: the caller asks
    the user and calls again with confirm_replace=True.
    """
    try:
        response = api_post(
            f"{AFTERCARE_API_URL}/api/v2/stories:generate",
            json={"confirm_replace": bool(confirm_replace)},
            headers=get_api_headers(),
            timeout=LLM_REQUEST_TIMEOUT
        )
        if response.status_code == 200:
            return {"success": True, "data": {"story_ideas": response.json().get("items", [])},
                    "message": "Story ideas generated!"}
        if response.status_code == 409:
            return {"success": False, "confirm_required": True, "message": _problem_message(response)}
        return {"success": False, "error": f"HTTP {response.status_code}", "message": _problem_message(response)}
    except requests.exceptions.ConnectionError:
        return {"success": False, "error": "Connection refused", "message": f"Could not connect to server at {AFTERCARE_API_URL}."}
    except requests.exceptions.Timeout:
        return {"success": False, "error": "Request timeout", "message": f"Request timed out after {LLM_TIMEOUT_DESCRIPTION}."}
    except Exception as e:
        return {"success": False, "error": str(e), "message": f"Unexpected error: {str(e)}"}

def get_strategic_survey_data():
    """Get strategic survey data from session state if available"""
    return getattr(st.session_state, 'strategic_survey_data', {})

def create_story_project(idea):
    """Create a project from a story idea, pre-filled with the Generated Story survey.

    BackEnd builds the pre-fill from the saved business survey and the idea, and adds
    the project without rewriting the project list (POST /api/v2/projects, CORE-38), so the
    web app and an AI assistant fill a new story project the same way.
    """
    try:
        response = api_post(
            f"{AFTERCARE_API_URL}/api/v2/projects",
            json={"name": idea.get('title') or None, "question_set": "Generated Story",
                  "story_idea_id": idea.get('id')},
            headers=get_api_headers(),
            timeout=10
        )
        if response.status_code == 201:
            return response.json().get("id")
        return None
    except requests.exceptions.ConnectionError:
        return None
    except Exception:
        return None

def _business_answers(survey_data):
    """{question_id: value} for the business questions in the form's data. StreamlitSurvey
    wraps values as {value: ...}; keys that aren't business questions are left out, as
    BackEnd refuses them. Blanks and a select's placeholder are sent too: they clear."""
    questions = {qid for page in get_business_survey_pages() for qid in page["questions"]}
    answers = {}
    for key, raw in (survey_data or {}).items():
        if key not in questions:
            continue
        answers[key] = raw.get("value") if isinstance(raw, dict) else raw
    return answers


def save_business_survey_data(survey_data):
    """Save the form's answers to the business profile (PATCH /api/v2/profile).

    If-Match carries the version this session loaded, so a save from a copy that's older
    than one saved elsewhere (another tab, an AI assistant) is refused, not applied.
    """
    answers = _business_answers(survey_data)
    if not answers:
        return {"success": True, "message": "Nothing to save yet."}
    headers = dict(get_api_headers())
    version = st.session_state.get("business_profile_version")
    if version is not None:
        headers["If-Match"] = f'"{version}"'
    try:
        response = api_patch(f"{AFTERCARE_API_URL}/api/v2/profile", json={"answers": answers},
                             headers=headers, timeout=10)
        if response.status_code == 200:
            st.session_state.business_profile_version = response.json().get("version")
            return {"success": True, "message": "Business survey saved successfully!"}
        return {"success": False, "message": _problem_message(response)}
    except requests.exceptions.ConnectionError:
        return {"success": False, "message": f"Could not connect to server at {AFTERCARE_API_URL}"}
    except Exception as e:
        return {"success": False, "message": f"Error saving business survey: {str(e)}"}

def get_business_survey_data():
    """The business profile (GET /api/v2/profile), as {survey_data: answers, version}.
    The version is kept for the next save's If-Match."""
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/profile", headers=get_api_headers(), timeout=10)
        if response.status_code == 200:
            body = response.json()
            st.session_state.business_profile_version = body.get("version")
            return {"survey_data": body.get("answers") or {}, "version": body.get("version")}
        st.error(f"Failed to fetch business survey data: {_problem_message(response)}")
        return {}
    except requests.exceptions.ConnectionError:
        st.error(f"Could not connect to server at {AFTERCARE_API_URL}")
        return {}
    except Exception as e:
        st.error(f"Error fetching business survey data: {str(e)}")
        return {}

def main():
    init_session_state()
    
    # Auto-load business survey data if not already loaded
    if not st.session_state.business_survey_loaded:
        business_data = get_business_survey_data()
        if business_data and 'survey_data' in business_data and business_data['survey_data']:
            loaded_data = business_data['survey_data']
            st.session_state.survey_data = loaded_data
            # Pre-populate StreamlitSurvey's internal state so register() finds
            # non-None values and sets st.session_state[widget_key] before rendering.
            # Without this, selectboxes default to index 0 (placeholder) in new sessions.
            survey_data_key = "__streamlit-survey-data_Business Content Discovery Survey"
            if survey_data_key not in st.session_state:
                # Answers saved before an option was respelled (e.g. the en dash in
                # "1–3 years") must be mapped onto the current option text here — a
                # session-state value absent from options makes the widget raise.
                option_map = {
                    fk: fd["options"]
                    for page in get_business_survey_pages()
                    for fk, fd in page["questions"].items()
                    if "options" in fd
                }
                st.session_state[survey_data_key] = {
                    k: {'value': canonicalize_option(v, option_map.get(k, [])), 'widget_key': k}
                    for k, v in loaded_data.items()
                    if v is not None
                }
        st.session_state.business_survey_loaded = True
    
    # Help opens at the survey page being shown. The guide has a section per page of the
    # shipped question file; a page beyond those falls back to the survey as a whole.
    page_topic = f"business-survey-page-{st.session_state.business_survey_current_page + 1}"
    with title_with_help(page_topic if page_topic in HELP_TOPICS else "business-survey"):
        st.markdown('<h1 class="main-header">🚀 Business Content Discovery Tool</h1>', unsafe_allow_html=True)

    # Show the survey directly without internal navigation
    show_survey_page()

def show_survey_page():
    """Display the multi-step survey"""
    survey = StreamlitSurvey("Business Content Discovery Survey")
    survey_pages = get_business_survey_pages()

    # Survey progress
    total_pages = len(survey_pages)
    current_page = st.session_state.business_survey_current_page

    st.markdown(f'<div class="progress-text">Survey Progress: {current_page + 1} of {total_pages}</div>',
                unsafe_allow_html=True)

    # Progress bar
    progress = (current_page + 1) / total_pages
    st.progress(progress)

    # Display current survey page
    if current_page < total_pages:
        page_config = survey_pages[current_page]
        create_survey_page(survey, page_config)
        
        # Save button for current page
        st.markdown("---")
        col1, col2 = st.columns([3, 1])
        with col1:
            st.write(f"**Current Page:** {page_config['title']}")
        with col2:
            if st.button("💾 Save Page", use_container_width=True, type="secondary"):
                # Initialize survey_data if it's None
                if st.session_state.survey_data is None:
                    st.session_state.survey_data = {}
                # Update session data with current survey data
                st.session_state.survey_data.update(survey.data)
                # Save to business survey table
                result = save_business_survey_data(st.session_state.survey_data)
                if result["success"]:
                    st.success("✅ Page saved successfully!")
                else:
                    st.error(f"❌ Save failed: {result['message']}")
        
        # Navigation buttons
        col1, col2, col3 = st.columns([1, 2, 1])
        
        with col1:
            if current_page > 0:
                if st.button("⬅️ Previous", use_container_width=True):
                    st.session_state.business_survey_current_page -= 1
                    st.rerun()
        
        with col3:
            if current_page < total_pages - 1:
                if st.button("Next ➡️", use_container_width=True, type="primary"):
                    # Validate required fields for current page
                    missing = missing_required_questions(survey.data, current_page)
                    if not missing:
                        # Initialize survey_data if it's None
                        if st.session_state.survey_data is None:
                            st.session_state.survey_data = {}
                        st.session_state.survey_data.update(survey.data)
                        st.session_state.business_survey_current_page += 1
                        st.rerun()
                    else:
                        st.error(missing_message(missing, "proceeding"))
            else:
                if st.button("💾 Save Business Survey", use_container_width=True, type="primary"):
                    missing = missing_required_questions(survey.data, current_page)
                    if not missing:
                        # Initialize survey_data if it's None
                        if st.session_state.survey_data is None:
                            st.session_state.survey_data = {}
                        st.session_state.survey_data.update(survey.data)
                        st.session_state.survey_completed = True
                        # Auto-save on completion
                        result = save_business_survey_data(st.session_state.survey_data)
                        if result["success"]:
                            st.success("✅ Survey completed and saved! Next: press ✨ Generate Story Ideas below "
                                       "to turn your background into story ideas.")
                        else:
                            st.warning("✅ Survey completed but save failed. Please use the Save Page button.")
                    else:
                        st.error(missing_message(missing, "completing the survey"))
    
        # Story creation button — last page only
        if current_page == total_pages - 1:
            if not st.session_state.story_ideas_loaded:
                saved = get_saved_story_ideas()
                if saved:
                    st.session_state.stories_llm_response = saved
                st.session_state.story_ideas_loaded = True
            st.markdown("---")
            with title_with_help("story-ideas"):
                st.markdown("### 📖 Generate Story Ideas")
            st.write("Use your skills and hobbies to generate personal story ideas for your target audience.")
            if st.button("✨ Generate Story Ideas", type="primary", use_container_width=True):
                if st.session_state.survey_data is None:
                    st.session_state.survey_data = {}
                st.session_state.survey_data.update(survey.data)
                # Story ideas are made from the saved profile, so save what's on the form first.
                saved = save_business_survey_data(st.session_state.survey_data)
                if saved["success"]:
                    st.session_state.stories_llm_loading = True
                    st.rerun()
                else:
                    st.error(f"❌ Save failed: {saved['message']}")

            if st.session_state.get("confirm_replace_stories"):
                st.warning(st.session_state.confirm_replace_stories)
                yes, no = st.columns(2)
                if yes.button("Replace the story ideas", type="primary", use_container_width=True):
                    st.session_state.pop("confirm_replace_stories", None)
                    st.session_state.stories_llm_loading = "confirmed"
                    st.rerun()
                if no.button("Keep the current story ideas", use_container_width=True):
                    st.session_state.pop("confirm_replace_stories", None)
                    st.rerun()

            if st.session_state.stories_llm_loading:
                confirmed = st.session_state.stories_llm_loading == "confirmed"
                with st.spinner("🤖 Generating story ideas from your background..."):
                    result = send_to_story_creation_llm(confirm_replace=confirmed)
                    st.session_state.stories_llm_loading = False
                    if result.get("confirm_required"):
                        st.session_state.confirm_replace_stories = result["message"]
                    else:
                        st.session_state.stories_llm_response = result
                    st.rerun()

            if st.session_state.stories_llm_response:
                st.markdown("---")
                if st.session_state.stories_llm_response["success"]:
                    st.success("✅ Story ideas generated!")
                    ideas = st.session_state.stories_llm_response.get("data", {}).get("story_ideas", [])
                    for i, idea in enumerate(ideas):
                        with st.expander(f"📖 {idea.get('title', 'Story Idea')}"):
                            st.write(f"**Angle:** {idea.get('story_angle', '')}")
                            st.write(f"**Why relevant:** {idea.get('why_relevant', '')}")
                            topics = idea.get('post_topics', [])
                            if topics:
                                st.write("**Post topics:**")
                                if isinstance(topics, list):
                                    for topic in topics:
                                        if not isinstance(topic, dict):
                                            st.write(f"&nbsp;&nbsp;{topic}")
                                            continue
                                        title = topic.get('topic_title', '')
                                        relevance = topic.get('relevance_to_story', '')
                                        channel = topic.get('channel', '')
                                        communities = topic.get('communities', [])
                                        communities_str = (', '.join(communities)
                                                           if isinstance(communities, list) else communities)
                                        where = " · ".join(part for part in (
                                            f"channel: {channel}" if channel else "",
                                            f"communities: {communities_str}" if communities_str else "",
                                        ) if part)
                                        suffix = f" *({where})*" if where else ""
                                        st.write(f"&nbsp;&nbsp;**{title}** — {relevance}{suffix}")
                                else:
                                    st.write(topics)
                            cols = st.columns(2)
                            cols[0].caption(f"Emotion: {idea.get('target_emotion', '')}")
                            cols[1].caption(f"Source: {idea.get('source', '')}")
                            if st.button("🚀 Create Project", key=f"create_project_{i}"):
                                idea_title = idea.get('title', f'Story Idea {i + 1}')
                                result = create_story_project(idea)
                                if result:
                                    st.success(f"✅ Project '{idea_title}' created! Open the Projects page to continue.")
                                else:
                                    st.error("Failed to create project. Check your connection.")
                else:
                    st.error(f"❌ {st.session_state.stories_llm_response['message']}")
                if st.button("🗑️ Clear Story Ideas"):
                    st.session_state.stories_llm_response = None
                    st.rerun()

def missing_required_questions(survey_data, page_index):
    """Return the question text of each unanswered required field on the page."""
    pages = get_business_survey_pages()
    if page_index >= len(pages):
        return []
    return missing_required(pages[page_index]["questions"], survey_data)

if __name__ == "__main__":
    main()

