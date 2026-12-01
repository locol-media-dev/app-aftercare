"""Help links open the guide at the right section, in a separate window (CORE-17/18/19).

Read-only, like the smoke tests: nothing is saved and no LLM is called. The point of
the separate window is that the app tab is left exactly as it was, so the tests check
that too - same URL, and text typed before the click still there.
"""
import re

import pytest
from playwright.sync_api import expect

import config
from pages import BusinessSurveyPage, ConfigManagerPage, FindYourVoicePage, HomePage, Sidebar
from pages.business_survey_page import PAGE_TITLES

pytestmark = pytest.mark.smoke

HELP_WINDOW = "aftercare-help"


def _anchor(link) -> str:
    return link.get_attribute("href").rsplit("#", 1)[1]


def _open_help(app_page, link):
    """Click a Help link and return the help window it opened (or reused)."""
    with app_page.context.expect_page() as popup:
        link.click()
    help_page = popup.value
    help_page.wait_for_load_state()
    return help_page


def test_help_page_is_served_and_lands_on_a_section(page):
    page.goto(f"{config.API_URL}/www/help/index.html#settings")
    expect(page).to_have_title("App Aftercare — Help")
    assert page.evaluate("document.querySelector(':target')?.id") == "settings"


def test_landing_page_help(login_page):
    link = login_page.help_link()
    assert _anchor(link) == "getting-started"
    assert link.get_attribute("target") == HELP_WINDOW


def test_help_opens_in_a_separate_window_and_leaves_the_app_alone(logged_in: HomePage):
    app_url = logged_in.page.url
    help_page = _open_help(logged_in.page, logged_in.help_link())

    assert help_page is not logged_in.page
    assert help_page.url.endswith("/www/help/index.html#home")
    assert logged_in.page.url == app_url
    logged_in.expect_loaded()


def test_second_help_click_reuses_the_help_window(logged_in: HomePage):
    _open_help(logged_in.page, logged_in.help_link())
    pages_after_first = len(logged_in.page.context.pages)

    Sidebar(logged_in.page).go_to_config_manager()
    config_manager = ConfigManagerPage(logged_in.page, logged_in.base_url)
    config_manager.wait_until_loaded()
    config_manager.help_link().click()

    assert len(logged_in.page.context.pages) == pages_after_first
    help_page = logged_in.page.context.pages[-1]
    expect(help_page).to_have_url(re.compile(r"#settings$"))


def test_typed_text_survives_opening_help(logged_in: HomePage):
    Sidebar(logged_in.page).go_to_find_your_voice()
    voice = FindYourVoicePage(logged_in.page, logged_in.base_url)
    voice.wait_until_loaded()
    # The create form's prompt: never submitted here, so nothing is saved.
    field = voice.main.input_by_label("Voice Prompt")
    field.fill("half-written voice prompt")

    _open_help(logged_in.page, voice.help_link())

    assert field.input_value() == "half-written voice prompt"


def test_each_screen_links_to_its_own_section(logged_in: HomePage):
    nav = Sidebar(logged_in.page)
    assert _anchor(nav.help_link()) == "table-of-contents"
    assert _anchor(logged_in.help_link()) == "home"

    survey = BusinessSurveyPage(logged_in.page, logged_in.base_url)
    logged_in.go_to_business_survey()
    survey.wait_until_loaded()
    for index in PAGE_TITLES:
        survey.go_to_page(index)
        survey.expect_on_page(index)
        assert _anchor(survey.help_link()) == f"business-survey-page-{index + 1}"

    nav.go_to_config_manager()
    config_manager = ConfigManagerPage(logged_in.page, logged_in.base_url)
    config_manager.wait_until_loaded()
    assert _anchor(config_manager.help_link()) == "settings"

    nav.go_to_find_your_voice()
    voice = FindYourVoicePage(logged_in.page, logged_in.base_url)
    voice.wait_until_loaded()
    assert _anchor(voice.help_link()) == "find-your-voice"
