"""🧩 My Apps end to end: the app page, its checks, and what happened (CORE-62 … CORE-64).

Needs a deployment with an app-scanner plugin, so in practice the Compose install with
the open-source plugins (`local-docker/`, or any install with app-scanner on). Skips
cleanly without one. The code scanner must be allowed to read QA_SCAN_APP_FOLDER (by
default this suite's own `fixtures/scan-app`, which pins an old lodash so there is one
known, fixable problem to find): put it inside APP_SCANNER_ROOT_1.

The tests run in file order on one app, made by the first and deleted by the last,
because a real scan takes a minute or more and every later test reads its result. A
test whose prerequisite failed skips rather than piling up unrelated failures.

Environment:
    QA_SCAN_APP_FOLDER   the fixture folder as the *host* sees it (default: this checkout)
    QA_CODE_SCANNER      the code scanner's display name (default: Trivy)
    QA_SCAN_TIMEOUT_S    how long a scan may take (default: 900)
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect

from pages import HomePage, MyAppsPage

pytestmark = [pytest.mark.writes, pytest.mark.scanners]

FOLDER = os.environ.get("QA_SCAN_APP_FOLDER") or str(Path(__file__).resolve().parents[1] / "fixtures" / "scan-app")
SCANNER = os.environ.get("QA_CODE_SCANNER", "Trivy")
SCAN_TIMEOUT = float(os.environ.get("QA_SCAN_TIMEOUT_S", "900"))
TOOL_WORDS = ("exit code", "refused", "succeeded", "queued", "truncated")

STATE: dict = {"name": f"QA scan app {time.strftime('%H%M%S')}"}


@pytest.fixture
def my_apps(logged_in: HomePage) -> MyAppsPage:
    page = MyAppsPage(logged_in.page)
    if not page.available():
        pytest.skip("This deployment has no app-scanner plugin, so no My Apps")
    return page


def need(key: str) -> None:
    if not STATE.get(key):
        pytest.skip(f"an earlier My Apps test didn't get as far as {key!r}")


def _open(my_apps: MyAppsPage) -> MyAppsPage:
    need("created")
    return my_apps.open_app(STATE["name"])


def test_adding_an_app_lands_on_its_page(my_apps: MyAppsPage):
    my_apps.add_app(STATE["name"], FOLDER, description="Made by the QA suite. Safe to delete.")
    STATE["created"] = True

    card = my_apps.card_text()
    assert STATE["name"] in card
    assert "Made by the QA suite" in card
    assert "Folder on this computer" in card and "scan-app" in card
    assert "Not running yet" in card
    assert my_apps.overall().startswith("Not checked yet")
    # A new app has nothing on yet, and is offered the checks that fit it.
    assert my_apps.row_names() == []
    expect(my_apps.recommended_button().first).to_be_visible()
    assert SCANNER in my_apps.more_check_names()
    # The sidebar lists it, with no section sub-links any more (CORE-64 replaced the tabs).
    assert my_apps.has_app(STATE["name"])
    assert my_apps.sidebar.root.locator('[class*="st-key-nav_toggle_app_"]').count() == 0


def test_checks_that_need_an_address_say_why_they_cant_run(my_apps: MyAppsPage):
    _open(my_apps)
    my_apps.main.expand("More checks you can turn on")
    more = my_apps.more_checks().inner_text()
    # The app isn't running anywhere, so the running-app checks can't be turned on.
    if "Can't run for this app" not in more:
        pytest.skip("no scanner here needs an address")
    assert "Edit app info" in more


def test_recommended_checks_start_and_finish_in_plain_words(my_apps: MyAppsPage):
    _open(my_apps)
    my_apps.turn_on_recommended()
    expect(my_apps.main.success("Turned on and started")).to_be_visible()
    assert SCANNER in my_apps.row_names()

    line = my_apps.wait_for_result(SCANNER, timeout_s=SCAN_TIMEOUT)
    STATE["scanned"] = True
    STATE["line"] = line
    assert not any(word in line.lower() for word in TOOL_WORDS), line
    # The fixture pins an old lodash: a code scanner finds something serious in it.
    assert "serious" in line or "worth fixing" in line, f"expected a finding, got {line!r}"
    assert "to look at" in my_apps.overall()
    assert my_apps.schedule_line(SCANNER).startswith(("Weekly", "Daily", "Not scheduled"))


def test_the_run_view_explains_what_happened(my_apps: MyAppsPage):
    need("scanned")
    _open(my_apps)
    dialog = my_apps.view(SCANNER)
    text = my_apps.wait_for_reading()

    # What happened: the AI reading if this install has a model, core's own summary if not.
    assert "What happened" in text
    has_reading = "What to do next" in text or "What this result means" in text
    has_summary = "thing" in text and "to look at" in text
    assert has_reading or has_summary, text[:800]
    assert "you're safe" not in text.lower() and "is secure" not in text.lower()
    STATE["reading"] = has_reading

    # What it found, grouped in plain words, with the finding's own advice.
    assert "What it found" in text
    assert "Serious" in text or "Worth fixing" in text
    finding = dialog.root.locator('[data-testid="stExpander"]').filter(has_text="lodash").first
    finding.locator("summary").click()
    my_apps.wait_until_idle()
    assert "Upgrade lodash" in finding.inner_text()
    my_apps.close_dialog()


def test_technical_details_show_the_scanners_own_output(my_apps: MyAppsPage):
    need("scanned")
    _open(my_apps)
    dialog = my_apps.view(SCANNER)
    my_apps.wait_for_reading()
    details = dialog.expand("Technical details")
    assert "Scanning" in details.inner_text()               # the timeline (CORE-62)
    toggle = details.locator('[data-testid="stCheckbox"] label, [data-testid="stToggle"] label').filter(
        has_text="Show the scanner's own output").first
    if toggle.count() == 0:
        pytest.skip("the scanner sent no output (a contract 1.4 plugin)")
    toggle.click()
    my_apps.wait_until_idle()
    # The section stays open around the output it now shows (it used to snap shut).
    details = my_apps.dialog_region().expander("Technical details").first
    expect(details.locator('[data-testid="stCode"]').first).to_be_visible()
    output = details.locator('[data-testid="stCode"]').first.text_content() or ""
    assert "── Scanning ──" in output
    assert "AKIA" not in output                              # nothing that looks like a key
    my_apps.close_dialog()


def test_reopening_shows_the_saved_reading(my_apps: MyAppsPage):
    need("scanned")
    if not STATE.get("reading"):
        pytest.skip("no AI model on this install, so there's no reading to save")
    _open(my_apps)
    my_apps.view(SCANNER)
    # Saved with the run: no "Reading the results…" the second time.
    expect(my_apps.dialog().get_by_text("Reading the results…")).to_have_count(0, timeout=5000)
    assert "Written by" in my_apps.dialog().inner_text()
    my_apps.close_dialog()


def test_the_schedule_is_changed_from_the_row(my_apps: MyAppsPage):
    need("scanned")
    _open(my_apps)
    my_apps.set_daily(SCANNER, "07:30")
    expect(my_apps.main.success(f"{SCANNER}: schedule saved.")).to_be_visible()
    line = my_apps.schedule_line(SCANNER)
    assert line.startswith("Daily · 07:30") and "next:" in line


def test_editing_the_app_info_comes_back_to_the_page(my_apps: MyAppsPage):
    _open(my_apps)
    my_apps.edit_description("Edited by the QA suite.")
    assert "Edited by the QA suite." in my_apps.card_text()
    assert STATE["name"] in my_apps.card_text()


def test_turning_a_check_off_moves_it_to_more_checks(my_apps: MyAppsPage):
    need("scanned")
    _open(my_apps)
    my_apps.turn_off(SCANNER)
    assert SCANNER not in my_apps.row_names()
    assert SCANNER in my_apps.more_check_names()


def test_deleting_the_app(my_apps: MyAppsPage):
    _open(my_apps)
    my_apps.delete_app()
    STATE["created"] = False
    assert not my_apps.has_app(STATE["name"])
