"""🔌 Connect an AI assistant: create, list and revoke assistant tokens (CORE-34).

Only exists when the deployment has AFTERCARE_MCP_ENABLED on: the page isn't registered
and the sidebar has no button for it otherwise (`Sidebar.has_connect_assistant()`).

A new token is shown exactly once, in the first code block after **Create token**,
and is gone on the next rerun - so `create_token()` reads it straight away and
returns it. Token rows have no keys of their own; each row is found by the token's
name, and its Revoke button is the keyed `revoke_<id>` inside it.
"""
from __future__ import annotations

import re

from playwright.sync_api import Locator, Page

from .sidebar import Sidebar
from .streamlit_app import StreamlitPage

#: Checkbox keys on the create form, by scope.
SCOPE_KEYS = {"read": "token_scope_read", "write": "token_scope_write", "generate": "token_scope_generate"}
EXPIRY_LABELS = {30: "30 days", 90: "90 days", 365: "1 year"}
TOKEN_RE = re.compile(r"aca_[A-Za-z0-9_\-]{20,}")


class ConnectAssistantPage(StreamlitPage):
    path = "/assistantTokens"
    title_text = "Connect an AI assistant"

    def __init__(self, page: Page, base_url: str | None = None):
        super().__init__(page, base_url)
        self.nav = Sidebar(page)

    def open_from_sidebar(self) -> "ConnectAssistantPage":
        self.nav.go_to_connect_assistant()
        self.wait_until_loaded()
        return self

    # ---- create ------------------------------------------------------------

    @property
    def form(self) -> Locator:
        return self.main.form("Expires after")

    def create_token(self, name: str, scopes=("read", "write", "generate"), expires_days: int = 30) -> str:
        """Fill in and submit the form; return the token shown (once) on success."""
        self.form.get_by_label("Name", exact=True).fill(name)
        for scope, key in SCOPE_KEYS.items():
            self.main.set_checkbox(key, scope in scopes)
        self.main.select_in(self.form.locator('[data-testid="stSelectbox"]'), EXPIRY_LABELS[expires_days])
        self.form.locator('button:visible:has(p:text-is("Create token"))').click()
        self.wait_until_idle()
        error = self.main.error()
        if error.count():
            raise AssertionError(f"Creating the token failed: {self.main.errors()}")
        return self.shown_token()

    def shown_token(self) -> str:
        """The token in the one-time code block, or AssertionError if none is shown."""
        blocks = self.main.root.locator('[data-testid="stCode"] code')
        for i in range(blocks.count()):
            match = TOKEN_RE.search(blocks.nth(i).inner_text())
            if match:
                return match.group(0)
        raise AssertionError("No assistant token is shown on the page")

    def token_visible(self) -> bool:
        return bool(TOKEN_RE.search(self.main.root.inner_text()))

    def shown_once_warning(self) -> Locator:
        return self.main.warning("This is the only time you'll see this token")

    def mcp_url(self) -> str:
        # The label is bold and the URL a <code> beside it: read the whole markdown block.
        text = self.main.root.locator('[data-testid="stMarkdown"]').filter(has_text="MCP URL:").first.inner_text()
        return text.split("MCP URL:", 1)[1].strip()

    def claude_code_snippet(self) -> str:
        blocks = self.main.root.locator('[data-testid="stCode"] code')
        for i in range(blocks.count()):
            text = blocks.nth(i).inner_text()
            if text.startswith("claude mcp add"):
                return text
        raise AssertionError("No Claude Code snippet is shown")

    # ---- the list ------------------------------------------------------------

    def token_row(self, name: str) -> Locator:
        """The row for one token: the columns block whose bold label starts with the name."""
        label = self.page.locator("strong").filter(
            has_text=re.compile(rf"^\s*{re.escape(name)}( \(signed in\))?\s*$"))
        return self.main.root.locator('[data-testid="stHorizontalBlock"]').filter(has=label).last

    def token_names(self) -> list[str]:
        labels = self.main.root.locator('[data-testid="stHorizontalBlock"] [data-testid="stMarkdown"] strong')
        return [labels.nth(i).inner_text().strip() for i in range(labels.count())]

    def status(self, name: str) -> str:
        """Active, Revoked or Expired, as the row shows it."""
        text = self.token_row(name).inner_text()
        for status in ("Active", "Revoked", "Expired"):
            if f"· {status}" in text:
                return status
        raise AssertionError(f"No status in the row for {name!r}: {text!r}")

    def revoke(self, name: str) -> None:
        self.token_row(name).locator('[class*="st-key-revoke_"] button').click()
        self.wait_until_idle()

    # ---- the skill -------------------------------------------------------------

    def skill_download(self) -> Locator:
        return self.main.root.locator('[data-testid="stDownloadButton"] button').filter(
            has_text="Download the skill")

    def oauth_hint(self) -> Locator:
        return self.main.info("approve it when App Aftercare asks")
