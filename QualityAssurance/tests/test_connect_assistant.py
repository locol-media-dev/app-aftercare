"""🔌 Connect an AI assistant: tokens created, shown once, used and revoked (CORE-34).

Needs LOCOL_MCP_ENABLED on the deployment; skips otherwise. Each test makes its own
token with a timestamped name and revokes it, so the QA account's list doesn't grow.
"""
from __future__ import annotations

import time

import pytest
from playwright.sync_api import expect

import config
from mcp_client import McpClient, mcp_status
from pages import ConnectAssistantPage, HomePage

pytestmark = [pytest.mark.mcp]


@pytest.fixture
def connect(mcp_enabled, logged_in: HomePage) -> ConnectAssistantPage:
    return ConnectAssistantPage(logged_in.page).open_from_sidebar()


def _name(label: str) -> str:
    return f"QA {label} {time.strftime('%H%M%S')}"


@pytest.mark.smoke
def test_page_is_in_the_sidebar_and_explains_itself(connect: ConnectAssistantPage):
    assert connect.nav.has_connect_assistant()
    assert connect.main.text("Nothing is ever posted for you").count() == 1
    expect(connect.form).to_be_visible()
    expect(connect.skill_download().first).to_be_visible()


@pytest.mark.writes
def test_a_token_is_shown_once_and_works(connect: ConnectAssistantPage):
    name = _name("shown once")
    token = connect.create_token(name, ("read",))
    expect(connect.shown_once_warning()).to_be_visible()
    assert connect.mcp_url() == f"{config.API_URL}/api/mcp"
    assert token in connect.claude_code_snippet()
    assert mcp_status(token) == 200

    # Any rerun - here, going back to the page - and it's gone for good.
    connect.open_from_sidebar()
    assert not connect.token_visible()
    assert connect.status(name) == "Active"
    connect.revoke(name)


@pytest.mark.writes
def test_scopes_chosen_on_the_page_are_the_tokens_scopes(connect: ConnectAssistantPage):
    name = _name("read only")
    token = connect.create_token(name, ("read",))
    tools = McpClient(token).tool_names()
    assert "get_overview" in tools and "save_draft" not in tools and "generate_drafts" not in tools
    connect.revoke(name)


@pytest.mark.writes
def test_revoking_cuts_the_assistant_off(connect: ConnectAssistantPage):
    name = _name("revoked")
    token = connect.create_token(name)
    assert mcp_status(token) == 200
    connect.open_from_sidebar()
    connect.revoke(name)
    assert connect.status(name) == "Revoked"
    assert mcp_status(token) == 401


@pytest.mark.writes
def test_an_empty_name_is_refused(connect: ConnectAssistantPage):
    with pytest.raises(AssertionError, match="Creating the token failed"):
        connect.create_token("")


def test_the_skill_downloads_as_a_zip(connect: ConnectAssistantPage, tmp_path):
    import zipfile
    with connect.page.expect_download() as download_info:
        connect.skill_download().first.click()
    path = tmp_path / "skill.zip"
    download_info.value.save_as(path)
    names = set(zipfile.ZipFile(path).namelist())
    assert {"locol-content-ai/SKILL.md", "locol-content-ai/reference.md", "locol-content-ai/LICENSE"} <= names
    skill = zipfile.ZipFile(path).read("locol-content-ai/SKILL.md").decode()
    assert skill.startswith("---\nname: locol-content-ai")
