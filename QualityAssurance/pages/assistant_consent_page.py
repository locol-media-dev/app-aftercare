"""The OAuth consent screen an assistant's sign-in lands on (CORE-43).

An assistant sends the browser to `<web>/?authorize=<request_id>`. That is a page load,
so it starts a fresh, signed-out session: the landing page shows "An AI assistant is
asking to connect…" above the login form, and after logging in the home page shows the
consent screen instead of the stage cards. Allow or Deny leads to a **Return to …** link
whose href carries the code (or the error) back to the assistant; the app doesn't
redirect by itself.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Locator, Page, expect

import config

from .login_page import LoginPage
from .streamlit_app import StreamlitPage


class AssistantConsentPage(StreamlitPage):
    path = "/"
    title_text = "Connect an AI assistant"

    def __init__(self, page: Page, base_url: str | None = None):
        super().__init__(page, base_url)

    def open_request(self, consent_url: str) -> LoginPage:
        """Follow the consent URL the authorize endpoint redirected to (signed out)."""
        self.page.goto(consent_url)
        login = LoginPage(self.page, self.base_url)
        login.wait_until_loaded()
        return login

    def asking_notice(self) -> Locator:
        return self.main.info("An AI assistant is asking to connect")

    def expect_shown(self) -> None:
        expect(self.main.text("wants to use your Locol Content AI account").first).to_be_visible(
            timeout=config.DEFAULT_TIMEOUT)

    def client_name(self) -> str:
        sentence = self.main.root.locator('[data-testid="stMarkdown"]').filter(has_text="wants to use")
        return sentence.locator("strong").first.inner_text().strip()

    def returns_to(self) -> str:
        return self.main.text("It will return to:").first.inner_text().split(":", 1)[1].strip()

    def signed_in_as(self) -> str:
        """The account the assistant will get, as the screen names it (CORE-45)."""
        notice = self.main.info("Signed in as").first
        return notice.locator("strong").first.inner_text().strip()

    def scope_lines(self) -> list[str]:
        items = self.main.root.locator("li")
        return [items.nth(i).inner_text().strip() for i in range(items.count())]

    def allow(self) -> None:
        self.main.click_key("authorize_allow")

    def deny(self) -> None:
        self.main.click_key("authorize_deny")

    def return_link(self) -> Locator:
        return self.main.root.locator('[data-testid="stLinkButton"] a').filter(has_text="Return to")

    def returned_query(self) -> dict:
        """The query string the Return link carries back to the assistant."""
        href = self.return_link().first.get_attribute("href") or ""
        return {key: values[0] for key, values in parse_qs(urlsplit(href).query).items()}

    def expired_warning(self) -> Locator:
        return self.main.warning("This sign-in request has expired")
