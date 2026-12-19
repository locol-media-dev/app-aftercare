"""Read-only checks that the page objects still line up with the app.

Deliberately free of writes: nothing here creates, edits or deletes anything in
the account under test, and nothing calls an LLM. They exist to catch the
locators going stale after a UI change, which is what usually breaks a page
object first.
"""
import os

import pytest

from pages import (
    BusinessSurveyPage,
    ConfigManagerPage,
    FindYourVoicePage,
    HomePage,
)
from pages.business_survey_page import PAGE_TITLES

pytestmark = pytest.mark.smoke


def test_landing_page_offers_login_and_register(login_page):
    assert login_page.headline.first.is_visible()
    login_page.open_register_tab()
    login_page.open_login_tab()
    assert login_page.login_button.is_enabled()


def test_landing_page_names_no_channel(login_page):
    """The product is multi-channel (CORE-30): the landing copy names none of them."""
    # inner_text() applies CSS, and the badge is styled upper-case.
    text = login_page.page.locator("body").inner_text().lower()
    assert "reddit" not in text
    assert "aftercare for vibecoders" in text


def test_login_rejects_empty_credentials(login_page):
    login_page.submit_login()
    assert login_page.error("Please enter both username and password").count() == 1


def test_home_shows_the_four_stages(logged_in: HomePage):
    assert logged_in.stage_titles() == [
        "Find Your Voice",
        "Business Survey",
        "Campaign Projects",
        "Content Editor",
    ]
    assert logged_in.content_editor_locked_note().count() == 1
    assert "reddit" not in logged_in.page.locator("body").inner_text().lower()


def test_business_survey_pages_are_reachable_from_the_sidebar(logged_in: HomePage):
    survey = BusinessSurveyPage(logged_in.page, logged_in.base_url)
    logged_in.go_to_business_survey()
    survey.wait_until_loaded()

    for index, title in PAGE_TITLES.items():
        survey.go_to_page(index)
        survey.expect_on_page(index)
        assert survey.page_heading() == title


def test_required_business_survey_fields_are_present(logged_in: HomePage):
    survey = BusinessSurveyPage(logged_in.page, logged_in.base_url)
    logged_in.go_to_business_survey()
    survey.wait_until_loaded()

    for key in ("business_name", "business_description", "industry", "target_audience"):
        assert survey.field(key).count() == 1, f"{key} is missing from page 1"
    # The follow-up only exists once "Other" is the chosen industry.
    assert survey.field("industry_other").count() == 0


def test_config_manager_lists_its_three_tabs(logged_in: HomePage):
    config_page = ConfigManagerPage(logged_in.page, logged_in.base_url)
    logged_in.nav.go_to_config_manager()
    config_page.wait_until_loaded()

    config_page.open_llms()
    assert config_page.llm(config_page.llm_names()[0]).count() == 1
    config_page.open_channels()
    config_page.open_prompts()


#: The channels and template changes every new account is seeded with (CORE-29).
SEEDED_CHANNELS = ["Blog", "Facebook", "LinkedIn", "Newsletter", "Reddit", "X"]
NEW_TEMPLATES = {"Generic Post (any channel)", "LinkedIn - Story Post", "X - Thread",
                 "First-person Narrative", "Open Ended Question", "Owned - Story to Lesson"}


def test_exactly_one_llm_is_in_use_and_it_is_the_default(logged_in: HomePage):
    config_page = ConfigManagerPage(logged_in.page, logged_in.base_url)
    logged_in.nav.go_to_config_manager()
    config_page.wait_until_loaded()
    config_page.open_llms()
    rows = config_page.in_use_llms()
    provided = config_page.provided_llms_in_use()
    assert len(rows) + len(provided) == 1, f"in use: rows {rows}, provided {provided}"
    if provided:
        # An LLM-provider plugin that is ready is the default for its owner, and Config
        # Manager says so (CORE-53). Only an automatic choice counts as "the default".
        label, automatic = provided[0]
        assert automatic, f"{label} is in use but was chosen, not the default"
    else:
        assert rows == ["App Aftercare Default"]


@pytest.mark.skipif(os.environ.get("QA_EXPECT_PROFILE") != "personal",
                    reason="Only for an app started with AFTERCARE_CONFIG_PROFILE=personal "
                           "(set QA_EXPECT_PROFILE=personal to run it)")
def test_personal_profile_lists_the_example_llms(logged_in: HomePage):
    """A self-hosted (Compose) account starts with five example rows (CORE-25)."""
    config_page = ConfigManagerPage(logged_in.page, logged_in.base_url)
    logged_in.nav.go_to_config_manager()
    config_page.wait_until_loaded()
    config_page.open_llms()
    names = config_page.llm_names()
    assert "App Aftercare Default" in names
    assert sorted(n for n in names if n.endswith("(example)")) == [
        "Anthropic Claude (example)", "Google Gemini (example)",
        "LM Studio on this computer (example)", "Ollama on this computer (example)",
        "OpenAI (example)",
    ]


def test_config_manager_lists_the_seeded_channels(logged_in: HomePage):
    config_page = ConfigManagerPage(logged_in.page, logged_in.base_url)
    logged_in.nav.go_to_config_manager()
    config_page.wait_until_loaded()
    config_page.open_channels()
    assert sorted(config_page.channel_names(), key=str.lower) == SEEDED_CHANNELS


def test_config_manager_lists_the_seeded_templates(logged_in: HomePage):
    config_page = ConfigManagerPage(logged_in.page, logged_in.base_url)
    logged_in.nav.go_to_config_manager()
    config_page.wait_until_loaded()
    config_page.open_prompts()
    names = set(config_page.prompt_names())
    assert NEW_TEMPLATES <= names, NEW_TEMPLATES - names


def test_find_your_voice_offers_the_writing_samples_box(logged_in: HomePage):
    voices = FindYourVoicePage(logged_in.page, logged_in.base_url)
    logged_in.nav.go_to_find_your_voice()
    voices.wait_until_loaded()

    assert voices.samples_box().is_visible()
    assert voices.samples_box().is_enabled()
    assert voices.analyse_button().is_enabled()


def test_find_your_voice_asks_for_more_than_a_line(logged_in: HomePage):
    """Too-short samples are refused in the page, before any AI call."""
    voices = FindYourVoicePage(logged_in.page, logged_in.base_url)
    logged_in.nav.go_to_find_your_voice()
    voices.wait_until_loaded()

    voices.submit_samples("Just one short line of my writing, nowhere near enough.")
    assert voices.too_short_error().count() == 1
