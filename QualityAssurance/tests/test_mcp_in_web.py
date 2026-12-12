"""What an assistant does over MCP is what the web app shows (CORE-33 acceptance).

The master story's promise: anything a skill creates or changes appears in the web app
on the next page load, in the same place the UI would have put it. Each test does one
thing over MCP (no AI calls) and then looks for it in the browser.
"""
from __future__ import annotations

import time

import pytest
from playwright.sync_api import expect

from pages import BusinessSurveyPage, CampaignProjectsPage, FindYourVoicePage, HomePage

pytestmark = [pytest.mark.mcp, pytest.mark.writes]


def test_a_project_and_its_ideas_appear_in_campaign_projects(campaign, logged_in: HomePage):
    projects = CampaignProjectsPage(logged_in.page)
    projects.nav.refresh_projects()
    assert campaign.name in projects.nav.project_names()
    assert projects.nav.idea_titles(campaign.name) == [i["title"] for i in campaign.ideas]


def test_an_idea_added_over_mcp_shows_its_fields(campaign, logged_in: HomePage):
    idea = campaign.ideas[0]
    card = CampaignProjectsPage(logged_in.page).open_idea_from_sidebar(campaign.name, idea["title"])
    assert card.platform() == campaign.channel
    assert card.goal() == "introduce"


def test_a_draft_saved_over_mcp_is_on_the_idea_card(campaign, mcp, logged_in: HomePage):
    idea = campaign.ideas[1]
    mcp.call("save_draft", project_id=campaign.project_id, idea_id=idea["idea_id"],
             text="## Saved by the assistant\n\nOne loaf, then ten.")
    card = CampaignProjectsPage(logged_in.page).open_idea_from_sidebar(campaign.name, idea["title"])
    assert card.has_generated_content()
    expect(card.details.get_by_text("One loaf, then ten.")).to_be_visible()
    # The Content Editor link appears once a draft exists.
    expect(card.open_content_editor()).to_be_visible()


def test_a_project_made_in_the_web_app_is_visible_over_mcp(mcp, mcp_enabled, logged_in: HomePage):
    """The other direction, through the new one-row create (POST /api/v2/projects, CORE-38)."""
    name = f"QA web {time.strftime('%Y-%m-%d %H%M%S')}"
    projects = CampaignProjectsPage(logged_in.page)
    projects.open_create_project()
    projects.create_project(name, question_set="Tell your story")
    listed = {p["name"]: p["project_id"] for p in mcp.call("list_projects")["items"]}
    assert name in listed
    assert mcp.call("get_project", project_id=listed[name])["question_set"] == "Tell your story"


def test_creating_projects_in_both_places_keeps_both(mcp, mcp_enabled, logged_in: HomePage):
    """The race CORE-38 fixed: the web app used to resave its whole project list."""
    stamp = time.strftime("%Y-%m-%d %H%M%S")
    projects = CampaignProjectsPage(logged_in.page)
    projects.nav.refresh_projects()  # the web app's list is now loaded...
    from_mcp = f"QA race mcp {stamp}"
    mcp.call("create_project", question_set="Tell your story", name=from_mcp)  # ...and goes stale
    from_web = f"QA race web {stamp}"
    projects.open_create_project()
    projects.create_project(from_web, question_set="Tell your story")
    names = {p["name"] for p in mcp.call("list_projects")["items"]}
    assert {from_mcp, from_web} <= names


def test_a_voice_saved_over_mcp_is_in_find_your_voice(mcp, mcp_enabled, logged_in: HomePage):
    name = f"QA voice {time.strftime('%H%M%S')}"
    mcp.call("save_voice", name=name, prompt="Short sentences. Plain words.")
    voices = FindYourVoicePage(logged_in.page)
    logged_in.nav.go_to_find_your_voice()
    voices.wait_until_loaded()
    assert name in voices.voice_names()


def test_business_survey_answers_over_mcp_show_on_the_survey(mcp, mcp_enabled, logged_in: HomePage):
    """Writes one answer the account already has, so the survey isn't changed."""
    current = mcp.call("get_business_survey")["answers"]
    name = current.get("business_name") or "QA Bakery"
    mcp.call("save_business_survey_answers", answers={"business_name": name}, page=1)
    survey = BusinessSurveyPage(logged_in.page)
    logged_in.go_to_business_survey()
    survey.wait_until_loaded()
    assert survey.answer("business_name") == name
