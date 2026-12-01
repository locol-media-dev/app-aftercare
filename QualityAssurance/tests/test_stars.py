"""Starred post ideas in the web app, and their agreement with MCP (CORE-44).

The campaign each test works on is made over MCP without any AI call (conftest.campaign),
so these need AFTERCARE_MCP_ENABLED but no LLM. Each test checks one direction of the
promise that a star set anywhere shows everywhere: the idea card, the sidebar's ⭐ in
place of 💡, the ⭐ Working on section, and get_overview over MCP.
"""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from pages import CampaignProjectsPage, HomePage

pytestmark = [pytest.mark.writes, pytest.mark.mcp]


def _working_on_label(campaign, idea) -> str:
    return f"{idea['title']} · {campaign.name}"


def _starred_over_mcp(mcp) -> set:
    return {s["idea_id"] for s in mcp.call("get_overview")["starred"]}


def test_a_star_set_on_the_card_shows_everywhere(campaign, mcp, logged_in: HomePage):
    idea = campaign.ideas[1]
    projects = CampaignProjectsPage(logged_in.page)
    card = projects.open_idea_from_sidebar(campaign.name, idea["title"])
    assert not card.is_starred()

    card.toggle_star()
    assert projects.idea(idea["title"]).is_starred()
    assert _working_on_label(campaign, idea) in projects.nav.working_on_items()
    assert idea["idea_id"] in _starred_over_mcp(mcp)

    projects.idea(idea["title"]).toggle_star()
    assert not projects.idea(idea["title"]).is_starred()
    assert _working_on_label(campaign, idea) not in projects.nav.working_on_items()
    assert idea["idea_id"] not in _starred_over_mcp(mcp)


def test_the_sidebar_marks_starred_ideas(campaign, mcp, logged_in: HomePage):
    first, second = campaign.ideas
    mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=second["idea_id"], starred=True)
    projects = CampaignProjectsPage(logged_in.page)
    projects.nav.refresh_projects()
    projects.nav.toggle_project(campaign.name)
    buttons = projects.nav.region.root.locator('[class*="st-key-nav_idea_"] button:visible')
    labels = [buttons.nth(i).inner_text().strip().lstrip("　") for i in range(buttons.count())]
    assert f"💡 {first['title']}" in labels
    assert f"⭐ {second['title']}" in labels


def test_a_star_set_over_mcp_leads_to_the_idea(campaign, mcp, login_page):
    idea = campaign.ideas[0]
    mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=idea["idea_id"], starred=True)
    # Log in after starring: Working on is read when the session starts.
    login_page.login()
    home = HomePage(login_page.page)
    home.expect_loaded()
    assert _working_on_label(campaign, idea) in home.nav.working_on_items()

    home.nav.open_working_on(idea["title"])
    projects = CampaignProjectsPage(home.page)
    expect(projects.idea(idea["title"]).header).to_be_visible()
    assert projects.idea(idea["title"]).is_starred()


def test_editing_an_idea_keeps_its_star(campaign, mcp, logged_in: HomePage):
    """Web saves ideas by resaving the whole list; the star must survive that."""
    idea = campaign.ideas[1]
    mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=idea["idea_id"], starred=True)
    projects = CampaignProjectsPage(logged_in.page)
    panel = projects.open_idea_from_sidebar(campaign.name, idea["title"]).edit()
    panel.set_goal("edited in the web app")
    panel.save()
    assert projects.idea(idea["title"]).is_starred()
    assert idea["idea_id"] in _starred_over_mcp(mcp)
    assert mcp.call("get_project", project_id=campaign.project_id)  # still readable


def test_deleting_an_idea_removes_its_star(campaign, mcp, logged_in: HomePage):
    idea = campaign.ideas[1]
    mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=idea["idea_id"], starred=True)
    projects = CampaignProjectsPage(logged_in.page)
    projects.open_idea_from_sidebar(campaign.name, idea["title"]).edit().delete()
    assert idea["idea_id"] not in _starred_over_mcp(mcp)
    assert _working_on_label(campaign, idea) not in projects.nav.working_on_items()


def test_starring_is_blocked_while_an_idea_is_being_edited(campaign, logged_in: HomePage):
    projects = CampaignProjectsPage(logged_in.page)
    projects.open_idea_from_sidebar(campaign.name, campaign.ideas[0]["title"]).edit()
    # The edit panel replaces the list, so no star toggle is reachable at all.
    assert projects.main.root.locator('[class*="st-key-star_"] button:visible').count() == 0
    projects.close_idea_editor()
