"""🧩 My Apps: the app list, adding an app, and one app's page (CORE-56, CORE-64).

One app's page, top to bottom:
- the **summary card** (bordered, with ✏️ Edit app info, key `my_apps_edit`), ending in
  an **Overall:** line;
- **Checks on this app**: one bordered row per turned-on scanner. A row's buttons are
  keyed `my_apps_row_<plugin>__<scanner>_<run|view|settings>`, and 🗓 is a popover in
  the same row. The row's first bold text is the scanner's name;
- **More checks you can turn on (n)**, an expander;
- the run view and ⚙️ settings, each an `st.dialog` (`[role="dialog"]`).

Only present while the deployment has an app-scanner plugin. `available()` says so from
the sidebar, where 🧩 My Apps has its ➕ (key `nav_add_app`) and one button per app
(`nav_app_<id>`).

The survey's widgets are keyed `<prefix>_<question id>`: `my_apps_new_…` when adding,
and `my_apps_<app id>_<updated>_…` when editing (found by suffix).
"""
from __future__ import annotations

import re
import time

from playwright.sync_api import Locator, Page, expect

import config

from .streamlit_app import StreamlitPage, StreamlitRegion, _quote

ROW_BUTTONS = '[class*="st-key-my_apps_row_"][class*="_run"]'
RUNNING_STATES = ("⏳ Waiting to start", "⏳ Running")


class MyAppsPage(StreamlitPage):
    path = "/myApps"
    title_text = "🧩 My Apps"

    def __init__(self, page: Page, base_url: str | None = None):
        super().__init__(page, base_url)

    # ---- getting here -----------------------------------------------------------

    def available(self) -> bool:
        return self.sidebar.button_by_key("nav_add_app").count() > 0

    def start_adding(self) -> "MyAppsPage":
        self.sidebar.click_key("nav_add_app")
        self.wait_until_loaded()
        return self

    def app_button(self, name: str) -> Locator:
        return self.sidebar.root.locator('[class*="st-key-nav_app_"] button:visible').filter(
            has=self.page.locator(f'p:text-matches("{re.escape(name)}$")'))

    def open_app(self, name: str) -> "MyAppsPage":
        self.app_button(name).first.click()
        self.wait_until_loaded()
        expect(self.card()).to_be_visible()
        return self

    def has_app(self, name: str) -> bool:
        return self.app_button(name).count() > 0

    # ---- adding and editing ---------------------------------------------------------

    def _new(self, qid: str) -> str:
        return f"my_apps_new_{qid}"

    def add_app(self, name: str, folder: str, description: str = "") -> "MyAppsPage":
        """Add an app whose code is the given folder on this computer, not running yet."""
        self.start_adding()
        self.main.fill_and_commit(self._new("app_name"), name)
        if description:
            self.main.fill_and_commit(self._new("app_description"), description)
        self.main.select(self._new("code_location"), "On this computer")
        self.main.fill_and_commit(self._new("code_path"), folder)
        self.main.select(self._new("runs_where"), "Not running yet")
        self.main.click("💾 Save app")
        expect(self.main.success("App saved")).to_be_visible()
        expect(self.card()).to_be_visible()
        return self

    def edit_widget(self, qid: str) -> Locator:
        return self.main.root.locator(f'[class*="st-key-my_apps_"][class$="_{qid}"], '
                                      f'[class*="st-key-my_apps_"][class*="_{qid} "]').first

    def edit_description(self, text: str) -> None:
        self.main.click_key("my_apps_edit")
        field = self.edit_widget("app_description").locator("textarea, input")
        field.fill(text)
        field.press("Tab")
        self.wait_until_idle()
        self.main.click("💾 Save")
        expect(self.main.success("Saved. The next check uses these answers.")).to_be_visible()

    def delete_app(self) -> None:
        self.main.click_key("my_apps_edit")
        expander = self.main.expand("🗑️ Delete app")
        expander.locator('[data-testid="stCheckbox"] label').click()
        self.wait_until_idle()
        expander.locator('button:visible:has(p:text-is("Delete app"))').click()
        self.wait_until_idle()
        expect(self.main.success("App deleted.")).to_be_visible()

    # ---- the summary card -------------------------------------------------------------

    def card(self) -> Locator:
        # The innermost block holding both ✏️ and the Overall line (later in document
        # order means deeper, so .last).
        return self.main.root.locator('[data-testid="stVerticalBlock"]').filter(
            has=self.page.locator(".st-key-my_apps_edit")).filter(has_text="Overall:").last

    def card_text(self) -> str:
        return self.card().inner_text()

    def overall(self) -> str:
        text = self.card_text()
        match = re.search(r"Overall:\s*(.+)", text)
        return match.group(1).strip() if match else ""

    # ---- the board ----------------------------------------------------------------------

    def recommended_button(self) -> Locator:
        return self.main.button("✨ Turn on the recommended checks")

    def turn_on_recommended(self) -> None:
        self.recommended_button().first.click()
        self.wait_until_idle()

    def run_all(self) -> None:
        self.main.click("▶ Run all")

    def rows(self) -> Locator:
        return self.main.root.locator('[data-testid="stHorizontalBlock"]').filter(
            has=self.page.locator(ROW_BUTTONS))

    def row_names(self) -> list[str]:
        rows = self.rows()
        return [rows.nth(i).locator("strong").first.inner_text().strip() for i in range(rows.count())]

    def row(self, name: str) -> Locator:
        return self.rows().filter(has=self.page.locator(f'strong:text-is("{_quote(name)}")')).first

    def row_text(self, name: str) -> str:
        return self.row(name).inner_text()

    def result_line(self, name: str) -> str:
        """The row's last-result cell: the line after the name and summary."""
        cells = self.row(name).locator('[data-testid="stColumn"]')
        return cells.nth(1).inner_text().strip()

    def schedule_line(self, name: str) -> str:
        return self.row(name).locator('[data-testid="stColumn"]').nth(2).inner_text().strip()

    def _row_button(self, name: str, action: str) -> Locator:
        return self.row(name).locator(f'[class*="st-key-my_apps_row_"][class*="_{action}"] button:visible')

    def run_now(self, name: str) -> None:
        self._row_button(name, "run").click()
        self.wait_until_idle()

    def wait_for_result(self, name: str, timeout_s: float | None = None) -> str:
        """Wait until the row's check has finished, and return its result line.

        The board refreshes itself every 5 s while a check runs (a fragment), so this
        just keeps reading the row.
        """
        deadline = time.monotonic() + (timeout_s or config.LLM_TIMEOUT / 1000 * 3)
        line = ""
        while time.monotonic() < deadline:
            self.wait_until_idle(timeout=60000)
            line = self.result_line(name)
            if not any(state in line for state in RUNNING_STATES):
                return line
            self.page.wait_for_timeout(5000)
        raise AssertionError(f"{name} was still running after the wait: {line!r}")

    # 🗓 schedule popover
    def set_daily(self, name: str, at: str = "07:30") -> None:
        self.row(name).locator('[data-testid="stPopover"] button:visible').first.click()
        popover = self.page.locator('[data-testid="stPopoverBody"]:visible').last
        kind = popover.locator('[class*="_kind"] input[role="combobox"]').first
        kind.click()
        kind.type("Every day", delay=10)
        self.main.option("Every day").click()
        self.wait_until_idle()
        popover = self.page.locator('[data-testid="stPopoverBody"]:visible').last
        clock = popover.locator('[class*="_time"] input').first
        clock.click()
        clock.fill(at)
        clock.press("Enter")
        self.wait_until_idle()
        popover.locator('button:visible:has(p:text-is("💾 Save"))').click()
        self.wait_until_idle()

    # ---- more checks ----------------------------------------------------------------------

    def more_checks(self) -> Locator:
        return self.main.root.locator('[data-testid="stExpander"]').filter(
            has_text=re.compile(r"More checks you can turn on \(\d+\)")).first

    def more_check_names(self) -> list[str]:
        if self.more_checks().count() == 0:
            return []
        self.main.expand("More checks you can turn on")
        names = self.more_checks().locator("strong")
        return [names.nth(i).inner_text().strip() for i in range(names.count())]

    # ---- dialogs ----------------------------------------------------------------------------

    def dialog(self) -> Locator:
        return self.page.locator('[role="dialog"]').last

    def dialog_region(self) -> StreamlitRegion:
        return StreamlitRegion(self.page, self.dialog())

    def close_dialog(self) -> None:
        self.page.keyboard.press("Escape")
        expect(self.page.locator('[role="dialog"]')).to_have_count(0)

    def view(self, name: str) -> StreamlitRegion:
        """📄: the run view of the row's latest run.

        Opening it can write the run's first AI reading ("What happened") in the same
        rerun, so it waits as long as an AI call may take. With Claude Code that's
        often over a minute.
        """
        self._row_button(name, "view").click()
        expect(self.dialog()).to_be_visible()
        self.wait_until_idle(timeout=config.LLM_TIMEOUT)
        return self.dialog_region()

    def wait_for_reading(self, timeout_ms: int | None = None) -> str:
        """What happened: wait out the AI reading (or the plain summary) and return it."""
        dialog = self.dialog()
        expect(dialog.get_by_text("What happened", exact=True)).to_be_visible()
        expect(dialog.get_by_text("Reading the results…")).to_have_count(0,
                                                                        timeout=timeout_ms or config.LLM_TIMEOUT)
        self.wait_until_idle(timeout=timeout_ms or config.LLM_TIMEOUT)
        return dialog.inner_text()

    def settings(self, name: str) -> StreamlitRegion:
        self._row_button(name, "settings").click()
        expect(self.dialog()).to_be_visible()
        self.wait_until_idle()
        return self.dialog_region()

    def turn_off(self, name: str) -> None:
        region = self.settings(name)
        region.root.locator('[data-testid="stPopover"] button:visible').filter(
            has_text="Turn this check off").first.click()
        self.page.locator('[data-testid="stPopoverBody"]:visible').last.locator(
            'button:visible:has(p:text-is("Yes, turn it off"))').click()
        self.wait_until_idle()
        expect(self.main.success(f"{name} is off.")).to_be_visible()
