"""Plain words for scan states (CORE-64) and scanner output cleaning (CORE-62). Pure functions."""

from datetime import datetime, timezone

import pytest

from domains.app_health import scan_output
from domains.app_health import scan_wording as w

NOW = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)   # a Monday
TZ = "America/New_York"
TOOL_WORDS = ("exit code", "refused", "succeeded", "queued", "truncated")


def run(status, **extra):
    return {"status": status, "created_at": "2026-11-23T14:00:00Z", "finished_at": "2026-11-23T14:02:00Z",
            "started_at": "2026-11-23T14:00:00Z", **extra}


@pytest.mark.parametrize("last, state, start", [
    (None, "never", "Not run yet"),
    (run("queued"), "waiting", "⏳ Waiting to start"),
    (run("running", duration_seconds=130, step="Downloading checks"), "running", "⏳ Running 2 min 10 s · Downloading checks"),
    (run("failed", message="No checks."), "failed", "⚠️ Couldn't finish"),
    (run("refused", message="Busy."), "failed", "⚠️ Didn't start"),
    (run("skipped", message="Your app wasn't running."), "skipped", "⏭️ Skipped: Your app wasn't running"),
    (run("succeeded", summary={}), "clean", "✅ No problems found"),
    (run("succeeded", summary={"high": 2, "medium": 1}), "serious", "🔴 2 serious · 🟠 1 worth fixing"),
    (run("succeeded", summary={"info": 3}), "minor", "🔵 3 minor"),
])
def test_result_lines(last, state, start):
    result = w.result_line(last, TZ, NOW)
    assert result["state"] == state and result["line"].startswith(start)
    assert not any(word in result["line"].lower() for word in TOOL_WORDS)


def test_a_clean_result_carries_the_coverage_note():
    result = w.result_line(run("succeeded", summary={}, message="Checked 1 lockfile."), TZ, NOW)
    assert result["note"] == "Checked 1 lockfile."


def test_a_quiet_run_says_so_on_hover():
    assert w.result_line(run("running", quiet=True), TZ, NOW)["hover"] == w.QUIET_NOTE


@pytest.mark.parametrize("iso, expected", [
    ("2026-11-23T14:02:00Z", "today 09:02"),
    ("2026-11-22T14:02:00Z", "yesterday 09:02"),
    ("2026-11-19T14:02:00Z", "Thu 09:02"),
    ("2026-11-02T14:02:00Z", "2 Nov"),
])
def test_when(iso, expected):
    assert w.when(iso, TZ, NOW) == expected


def test_schedule_lines():
    assert w.schedule_line({"kind": "off"}) == "Not scheduled"
    assert w.schedule_line({"kind": "daily", "time": "09:00"}) == "Daily · 09:00"
    assert w.schedule_line({"kind": "weekly", "time": "09:00", "day": "mon"}) == "Weekly · Mon 09:00"


def test_next_run_daily_and_weekly():
    # 10:00 in New York on Monday 23 Nov.
    assert w.next_run_line({"kind": "daily", "time": "09:00"}, TZ, NOW) == "next: tomorrow 09:00"
    assert w.next_run_line({"kind": "daily", "time": "18:00"}, TZ, NOW) == "next: today 18:00"
    assert w.next_run_line({"kind": "weekly", "time": "09:00", "day": "wed"}, TZ, NOW) == "next: Wed 09:00"
    assert w.next_run_line({"kind": "off"}, TZ, NOW) == ""


def test_next_run_keeps_wall_clock_time_across_a_dst_change():
    # Clocks went back in New York on 1 Nov 2026. 09:00 on 2 Nov is 14:00 UTC, not 13:00.
    before = datetime(2026, 10, 31, 20, 0, tzinfo=timezone.utc)
    moment = w.next_run({"kind": "weekly", "time": "09:00", "day": "mon"}, TZ, before)
    assert moment == datetime(2026, 11, 2, 14, 0, tzinfo=timezone.utc)


def test_overall_line():
    rows = [{"result": {"state": "serious"}, "latest_success": run("succeeded", summary={"high": 1, "medium": 3})},
            {"result": {"state": "failed"}, "latest_success": None}]
    line = w.overall_line(rows, TZ, NOW)
    assert line.startswith("🔴 4 things to look at, 1 of them serious")
    assert "1 check couldn't finish" in line and "last checked today" in line
    assert w.overall_line([], TZ, NOW).startswith("Not checked yet")
    clean = [{"result": {"state": "clean"}, "latest_success": run("succeeded", summary={})}]
    assert w.overall_line(clean, TZ, NOW).startswith("✅ No problems found by 1 check")


def test_rows_sort_what_needs_attention_first():
    rows = [{"name": n, "result": {"state": s}} for n, s in
            (("a", "clean"), ("b", "never"), ("c", "failed"), ("d", "running"), ("e", "serious"))]
    assert [r["name"] for r in sorted(rows, key=w.sort_key)] == ["c", "e", "d", "a", "b"]


def test_groups_come_from_needs_not_names():
    assert w.group_for(["code"]) == "code" and w.group_for(["url"]) == "url" and w.group_for([]) == "other"


@pytest.mark.parametrize("status", ["succeeded", "failed", "skipped", "refused", "running"])
def test_plain_summary_never_says_safe(status):
    text = w.plain_summary(run(status, summary={}, message="A message."), {"name": "Example",
                                                                          "not_checked": "Logins."})
    assert "safe" not in text.lower() and "secure" not in text.lower()
    assert not any(word in text.lower() for word in TOOL_WORDS)


def test_plain_summary_for_nothing_found_says_what_it_means():
    text = w.plain_summary(run("succeeded", summary={}), {"name": "Example", "not_checked": "Logins."})
    assert "What it doesn't check: Logins." in text and "not that the app has no problems" in text


# ---- scanner output (CORE-62) --------------------------------------------------------

def test_clean_strips_escapes_and_keeps_newlines_and_tabs():
    text, cut = scan_output.clean("\x1b[1;32mok\x1b[0m\tdone\r\nnext\x00")
    assert (text, cut) == ("ok\tdone\nnext", False)


@pytest.mark.parametrize("secret", [
    "AKIAIOSFODNN7EXAMPLE", "sk-ant-api03-abcdefghijklmnopqrstuvwx", "sk-proj-abcdefghijklmnopqrstuvwx",
    "ghp_abcdefghijklmnopqrstuvwxyz0123", "xoxb-1234567890-abcdef",
])
def test_masks_hide_common_key_shapes(secret):
    assert secret not in scan_output.mask(f"found {secret} here")


def test_assigned_secrets_keep_their_name():
    assert scan_output.mask("api_key = 'abcd1234efgh'") == f"api_key = {scan_output.HIDDEN}'"


def test_ordinary_output_is_left_alone():
    line = "Number of language-specific files: 1 (npm)"
    assert scan_output.mask(line) == line


def test_every_mask_compiles():
    scan_output.reload_masks()
    assert "aws-access-key-id" in scan_output.mask_names() and len(scan_output.mask_names()) >= 8
