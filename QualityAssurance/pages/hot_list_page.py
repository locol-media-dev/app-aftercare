"""🔥 Hot List - starred ideas and recently worked-on ones, across projects (CORE-46).

Two tables, ⭐ Starred and 🕒 Recently worked on. Each row's buttons are keyed
`hot_<table>_<action>_<project_id>_<idea_id>` (table: starred | recent, action:
star | open), so a row is the `st.columns` block holding that star button, and its
title is the row's bold text. Above the tables sit the start-page toggle (CORE-47,
key `hot_list_start_page`) and 🔄 Refresh.
"""
from __future__ import annotations

from playwright.sync_api import Locator, Page

from .sidebar import Sidebar
from .streamlit_app import StreamlitPage

STARRED = "starred"
RECENT = "recent"


class HotListPage(StreamlitPage):
    path = "/hotList"
    title_text = "🔥 Hot List"

    def __init__(self, page: Page, base_url: str | None = None):
        super().__init__(page, base_url)
        self.nav = Sidebar(page)

    def open_from_sidebar(self) -> "HotListPage":
        self.nav.go_to_hot_list()
        self.wait_until_loaded()
        return self

    # ---- rows -------------------------------------------------------------

    def _rows(self, table: str) -> Locator:
        return self.main.root.locator('[data-testid="stHorizontalBlock"]').filter(
            has=self.page.locator(f'[class*="st-key-hot_{table}_star_"]')
        )

    def _titles(self, table: str) -> list[str]:
        rows = self._rows(table)
        return [rows.nth(i).locator("strong").first.inner_text().strip() for i in range(rows.count())]

    def starred_titles(self) -> list[str]:
        return self._titles(STARRED)

    def recent_titles(self) -> list[str]:
        return self._titles(RECENT)

    def row(self, title: str) -> Locator:
        """The row for an idea, in whichever table it is."""
        rows = self.main.root.locator('[data-testid="stHorizontalBlock"]').filter(
            has=self.page.locator('[class*="st-key-hot_"][class*="_star_"]')
        )
        return rows.filter(has=self.page.locator(f'strong:text-is("{title}")')).first

    def toggle_star(self, title: str) -> None:
        """☆ on a recent row stars it; ⭐ on a starred row unstars it. Saves at once."""
        self.row(title).locator('[class*="_star_"] button:visible').click()
        self.wait_until_idle()

    def open(self, title: str) -> None:
        """Open: Campaign Projects at that idea."""
        self.row(title).locator('[class*="_open_"] button:visible').click()
        self.wait_until_idle()

    def has_editor_link(self, title: str) -> bool:
        return self.row(title).locator('[data-testid="stLinkButton"] a').count() > 0

    def editor_url(self, title: str) -> str:
        return self.row(title).locator('[data-testid="stLinkButton"] a').first.get_attribute("href") or ""

    # ---- empty / errors ---------------------------------------------------

    def nothing_starred(self) -> Locator:
        return self.main.info("Nothing starred yet.")

    def no_recent(self) -> Locator:
        return self.main.info("No drafts yet.")

    # ---- start page (CORE-47) ---------------------------------------------

    def start_page_toggle(self) -> Locator:
        return self.main.widget("hot_list_start_page").locator('input[type="checkbox"]')

    def opens_at_login(self) -> bool:
        return self.start_page_toggle().is_checked()

    def set_opens_at_login(self, on: bool) -> None:
        if self.opens_at_login() != on:
            # The input itself is visually hidden; click its label.
            self.main.widget("hot_list_start_page").locator("label").first.click()
            self.wait_until_idle()

    def refresh(self) -> None:
        self.main.click_key("hot_list_refresh")
