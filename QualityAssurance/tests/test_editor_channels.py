"""CORE-29: the Content Editor offers templates by channel tag.

The editor is only reachable from an idea that already has a draft (the 📝 Content
Editor link appears once one exists), and making a draft costs an LLM call. So this
test is read-only and looks for an existing drafted idea in the account; on a fresh
account with no draft it skips, and says why. The same filtering is covered without a
browser by BackEnd's tests/test_seed_content.py.
"""
import pytest

from pages import CampaignProjectsPage, HomePage
from pages.content_editor_page import ContentEditorPage

pytestmark = pytest.mark.smoke


def _first_drafted_idea(home: HomePage):
    projects = CampaignProjectsPage(home.page, home.base_url)
    home.go_to_campaign_projects()
    projects.wait_until_loaded()
    for name in projects.nav.project_names():
        projects.nav.open_project(name)
        projects.wait_until_idle()
        for title in projects.idea_titles():
            card = projects.idea(title)
            if card.open_content_editor().count():
                return card
    return None


def test_linkedin_offers_social_and_linkedin_templates_but_not_reddit_only_ones(logged_in: HomePage):
    card = _first_drafted_idea(logged_in)
    if card is None:
        pytest.skip("No idea with a draft in this account, so the Content Editor can't be "
                    "opened without an LLM call. Covered by BackEnd test_seed_content.py.")
    editor = ContentEditorPage.open_from(card)
    editor.wait_until_item_loaded()

    editor.select_channel("LinkedIn")
    names = editor.prompt_names()
    assert "First-person Narrative" in names
    assert "LinkedIn - Lesson Learned" in names
    assert "Reddit AMA Introduction" not in names

    editor.select_channel("Blog")
    names = editor.prompt_names()
    assert "First-person Narrative" not in names
    assert "Owned - Story to Lesson" in names
