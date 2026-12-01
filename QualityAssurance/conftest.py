"""Shared fixtures.

`logged_in` is the one most tests want: a browser page already signed in and
sitting on the home page. Note that Streamlit keeps authentication in session
state, so a fixture must not reload the page afterwards - navigate with the
sidebar instead.
"""
from __future__ import annotations

import pytest
from playwright.sync_api import Page

import config
from pages import HomePage, LoginPage


@pytest.fixture(scope="session")
def base_url() -> str:
    return config.WEB_URL


@pytest.fixture(autouse=True)
def _timeouts(page: Page) -> None:
    page.set_default_timeout(config.DEFAULT_TIMEOUT)
    page.set_default_navigation_timeout(config.DEFAULT_TIMEOUT)


@pytest.fixture
def login_page(page: Page, base_url: str) -> LoginPage:
    return LoginPage(page, base_url).open()


@pytest.fixture
def logged_in(login_page: LoginPage) -> HomePage:
    """Signed in as the configured account, on the home page."""
    login_page.login()
    home = HomePage(login_page.page, login_page.base_url)
    home.expect_loaded()
    return home


# ---- MCP interface (CORE-32 … CORE-44) --------------------------------------------
#
# The MCP tests need a deployment with AFTERCARE_MCP_ENABLED on (Compose has it by default)
# and skip cleanly otherwise. Assistant tokens can only be created from a logged-in
# browser session, so the session fixture below creates them through the real
# 🔌 Connect an AI assistant page, once per run, and revokes them at the end.

import time  # noqa: E402

from mcp_client import McpClient, mcp_status  # noqa: E402

QA_TOKEN_PREFIX = "QA suite"


@pytest.fixture(scope="session")
def mcp_enabled() -> None:
    status = mcp_status()
    if status == 404:
        pytest.skip("MCP is off on this deployment (set AFTERCARE_MCP_ENABLED=true)")
    if status != 401:
        pytest.fail(f"/api/mcp without a token answered {status}, expected 401")


@pytest.fixture(scope="session")
def assistant_tokens(mcp_enabled, browser, base_url):
    """{'all': token, 'read': token}, created through the UI and revoked afterwards.

    The app allows 10 token creations per user per hour, so repeated runs can set
    QA_MCP_TOKEN (all three scopes) and QA_MCP_READ_TOKEN (Read only) to reuse tokens
    made on the Connect page instead. Those are left as they are afterwards.
    """
    import os
    from pages import ConnectAssistantPage, HomePage, LoginPage

    given = {"all": os.environ.get("QA_MCP_TOKEN", "").strip(),
             "read": os.environ.get("QA_MCP_READ_TOKEN", "").strip()}
    if all(given.values()):
        yield given
        return

    context = browser.new_context()
    page = context.new_page()
    page.set_default_timeout(config.DEFAULT_TIMEOUT)
    LoginPage(page, base_url).open().login()
    HomePage(page, base_url).expect_loaded()
    connect = ConnectAssistantPage(page, base_url).open_from_sidebar()

    stamp = time.strftime("%H%M%S")
    names = {"all": f"{QA_TOKEN_PREFIX} all {stamp}", "read": f"{QA_TOKEN_PREFIX} read {stamp}"}
    tokens = {
        "all": connect.create_token(names["all"], ("read", "write", "generate")),
        "read": connect.create_token(names["read"], ("read",)),
    }
    yield tokens

    connect.open_from_sidebar()
    for name in names.values():
        if connect.token_row(name).count() and connect.status(name) == "Active":
            connect.revoke(name)
    context.close()


@pytest.fixture
def mcp(assistant_tokens) -> McpClient:
    """An MCP client with Read, Edit and Generate access, as the QA account."""
    return McpClient(assistant_tokens["all"])


@pytest.fixture
def mcp_read_only(assistant_tokens) -> McpClient:
    return McpClient(assistant_tokens["read"])


@pytest.fixture
def campaign(mcp):
    """A fresh campaign with two post ideas, made over MCP without any AI call.

    Projects can't be deleted (not in the app, not over MCP), so each run leaves one
    project named "QA MCP <time>" behind; its ideas are removed afterwards.
    """
    from types import SimpleNamespace

    channels = [c for c in mcp.call("list_channels")["items"] if c["enabled"]]
    assert channels, "the QA account has no enabled channel"
    channel = channels[0]
    content_type = (channel["content_types"] or ["story"])[0]
    name = f"QA MCP {time.strftime('%Y-%m-%d %H%M%S')}"
    project = mcp.call("create_project", question_set="Tell your story", name=name)
    pid = project["project_id"]
    # The web app shows a project's ideas only once its survey has answers ("Please
    # complete the strategic survey first!"), as a real user's would.
    mcp.call("save_project_survey_answers", project_id=pid,
             answers={"q1": "It started in a garden shed.", "q8": [channel["name"]]})
    ideas = [
        mcp.call("add_post_idea", project_id=pid, title=f"{name} intro", description="Why we started",
                 content_type=content_type, platform=channel["name"], goal="introduce")["idea"],
        mcp.call("add_post_idea", project_id=pid, title=f"{name} second", description="The first customer",
                 content_type=content_type, platform=channel["name"], goal="trust")["idea"],
    ]
    yield SimpleNamespace(name=name, project_id=pid, ideas=ideas, channel=channel["name"])

    for idea in ideas:
        try:
            mcp.call("delete_post_idea", project_id=pid, idea_id=idea["idea_id"], confirm=True)
        except AssertionError:
            pass  # already deleted by the test
