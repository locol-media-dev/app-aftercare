"""The 🔥 Hot List screen and the start-page choice (CORE-46, CORE-47).

Each test works on a fresh campaign made over MCP with no AI call (conftest.campaign);
a draft is saved with save_draft (Edit scope) to put an idea in the recent list. The
QA account is shared with other tests, so assertions are about this campaign's ideas
being in or out of a table, never about a table's whole contents.
"""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from pages import CampaignProjectsPage, HomePage, HotListPage, LoginPage

pytestmark = [pytest.mark.writes, pytest.mark.mcp]


def _draft(mcp, campaign, idea):
    mcp.call("save_draft", project_id=campaign.project_id, idea_id=idea["idea_id"],
             text="A draft saved by the QA suite.")


def test_the_screen_shows_what_catch_me_up_shows(campaign, mcp, logged_in: HomePage):
    first, second = campaign.ideas
    mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=first["idea_id"], starred=True)
    _draft(mcp, campaign, second)

    hot = HotListPage(logged_in.page).open_from_sidebar()
    overview = mcp.call("get_overview")
    assert hot.starred_titles() == [s["title"] for s in overview["starred"]]
    assert hot.recent_titles() == [r["title"] for r in overview["recent"]]
    assert first["title"] in hot.starred_titles()
    assert second["title"] in hot.recent_titles()
    assert hot.has_editor_link(second["title"])
    assert f"item_id={second['idea_id']}" in hot.editor_url(second["title"])


def test_star_from_recent_and_unstar_from_starred(campaign, mcp, logged_in: HomePage):
    idea = campaign.ideas[1]
    _draft(mcp, campaign, idea)
    hot = HotListPage(logged_in.page).open_from_sidebar()
    assert idea["title"] in hot.recent_titles()

    hot.toggle_star(idea["title"])
    assert idea["title"] in hot.starred_titles()
    assert idea["title"] not in hot.recent_titles()
    assert idea["idea_id"] in {s["idea_id"] for s in mcp.call("get_overview")["starred"]}
    assert f"{idea['title']} · {campaign.name}" in hot.nav.working_on_items()

    hot.toggle_star(idea["title"])
    assert idea["title"] not in hot.starred_titles()
    # Its draft is the newest, so it's back among the recent ones.
    assert idea["title"] in hot.recent_titles()
    assert idea["idea_id"] not in {s["idea_id"] for s in mcp.call("get_overview")["starred"]}
    assert f"{idea['title']} · {campaign.name}" not in hot.nav.working_on_items()


def test_a_star_set_elsewhere_shows_on_refresh(campaign, mcp, logged_in: HomePage):
    idea = campaign.ideas[0]
    hot = HotListPage(logged_in.page).open_from_sidebar()
    assert idea["title"] not in hot.starred_titles()
    mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=idea["idea_id"], starred=True)
    hot.refresh()
    assert idea["title"] in hot.starred_titles()


def test_open_lands_on_the_idea(campaign, mcp, logged_in: HomePage):
    idea = campaign.ideas[1]
    mcp.call("set_post_idea_star", project_id=campaign.project_id, idea_id=idea["idea_id"], starred=True)
    hot = HotListPage(logged_in.page).open_from_sidebar()
    hot.open(idea["title"])
    projects = CampaignProjectsPage(hot.page)
    expect(projects.idea(idea["title"]).header).to_be_visible()
    assert projects.idea(idea["title"]).is_starred()


def test_the_hot_list_can_be_the_start_page(campaign, logged_in: HomePage):
    hot = HotListPage(logged_in.page).open_from_sidebar()
    assert not hot.opens_at_login(), "the QA account should start with Home as its start page"
    try:
        hot.set_opens_at_login(True)
        hot.nav.go_home()
        HomePage(hot.page).logout()

        login = LoginPage(hot.page)
        login.login()
        hot.wait_until_loaded()
        assert hot.opens_at_login()

        # Once per login: Home is still Home, and stays there.
        hot.nav.go_home()
        home = HomePage(hot.page)
        home.expect_loaded()
        home.wait_until_idle()
        expect(home.main.heading("🔥 Hot List")).to_have_count(0)
    finally:
        hot = HotListPage(logged_in.page).open_from_sidebar()
        hot.set_opens_at_login(False)

    hot.nav.go_home()
    HomePage(hot.page).logout()
    LoginPage(hot.page).login()
    HomePage(hot.page).expect_loaded()
