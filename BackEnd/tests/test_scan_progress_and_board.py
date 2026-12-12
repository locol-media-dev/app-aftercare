"""Scan progress and output (CORE-62), the app page's board (CORE-64), and the two
plain-words explanations (CORE-60, CORE-63). Hermetic: a fake scanner plugin, a fake LLM."""

import pytest

from domains.app_health import scan_explain
from domains.app_health import scan_output
from domains.app_health import scans
from test_app_scanner import (  # noqa: F401  (fixtures, used by name)
    APP_ANSWERS, FINDING, SCANNER_ID, _enable, _fresh, _make_app, _queued_run, http, plugin_call, scanner,
)


# ---- CORE-62: steps, progress, output ------------------------------------------

def test_steps_build_a_timeline_and_progress_follows_the_step(http, scanner):
    _app, run = _queued_run(http, scanner)
    path = f"/scans/{run['id']}/status"
    assert plugin_call("PUT", path, json={"status": "running", "step": "Downloading the checks"}).status_code == 200
    assert plugin_call("PUT", path, json={"status": "running", "step": "Downloading the checks",
                                          "progress": 40}).status_code == 200
    plugin_call("PUT", path, json={"status": "running", "step": "Scanning", "progress": 10})
    detail = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()
    assert detail["status"] == "running" and detail["step"] == "Scanning" and detail["progress"] == 10
    # The same label twice is one entry; a new label starts another.
    assert [s["label"] for s in detail["steps"]] == ["Downloading the checks", "Scanning"]
    assert detail["steps"][-1]["current"] is True


def test_progress_outside_0_to_100_is_refused(http, scanner):
    _app, run = _queued_run(http, scanner)
    response = plugin_call("PUT", f"/scans/{run['id']}/status", json={"status": "running", "progress": 101})
    assert response.status_code == 422


def test_the_timeline_keeps_the_last_20_steps(http, scanner):
    _app, run = _queued_run(http, scanner)
    for i in range(25):
        plugin_call("PUT", f"/scans/{run['id']}/status", json={"status": "running", "step": f"Step {i}"})
    steps = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()["steps"]
    assert len(steps) == scans.MAX_STEPS and steps[-1]["label"] == "Step 24"


def test_output_is_replaced_cleaned_and_masked(http, scanner):
    _app, run = _queued_run(http, scanner)
    path = f"/scans/{run['id']}/status"
    plugin_call("PUT", path, json={"status": "running", "output": "first"})
    plugin_call("PUT", path, json={"status": "running",
                                   "output": "\x1b[31mred\x1b[0m line\r\nkey AKIAIOSFODNN7EXAMPLE\npassword=hunter22\x07"})
    output = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/output").json()
    assert "first" not in output["text"]                      # replaced, not appended
    assert "red line" in output["text"] and "\x1b" not in output["text"] and "\x07" not in output["text"]
    assert "AKIAIOSFODNN7EXAMPLE" not in output["text"] and "hunter22" not in output["text"]
    assert "password=" + scan_output.HIDDEN in output["text"]
    assert http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()["has_output"] is True


def test_output_keeps_the_last_64_kb(http, scanner):
    _app, run = _queued_run(http, scanner)
    big = "\n".join(f"line {i:06d}" for i in range(20000)) + "\nTHE ERROR AT THE END"
    plugin_call("PUT", f"/scans/{run['id']}/result", json={"findings": [], "output": big})
    output = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/output").json()
    assert output["cut"] is True and output["text"].endswith("THE ERROR AT THE END")
    assert len(output["text"].encode()) <= scan_output.OUTPUT_LIMIT


def test_a_contract_1_4_plugin_still_works(http, scanner):
    _app, run = _queued_run(http, scanner)
    assert plugin_call("PUT", f"/scans/{run['id']}/status", json={"status": "running"}).status_code == 200
    plugin_call("PUT", f"/scans/{run['id']}/result", json={"findings": [FINDING]})
    detail = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()
    assert detail["steps"] == [] and detail["has_output"] is False and detail["status"] == "succeeded"


def test_a_quiet_run_is_noted_not_changed(http, scanner, monkeypatch):
    _app, run = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{run['id']}/status", json={"status": "running", "step": "Scanning"})
    real = scans.time.time
    monkeypatch.setattr(scans.time, "time", lambda: real() + scans.QUIET_AFTER_SECONDS + 5)
    detail = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()
    assert detail["quiet"] is True and detail["status"] == "running"


def test_output_goes_with_retention_and_app_delete(http, scanner):
    app, run = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{run['id']}/result", json={"findings": [], "output": "hello"})
    assert http.delete(f"/api/v2/apps/{app['id']}").status_code == 200
    conn = scans_conn()
    try:
        for table in ("scan_run_output", "scan_run_steps", "scan_run_explanations"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    finally:
        conn.close()


def scans_conn():
    from domains.app_health import apps
    return apps._connect()


def test_another_users_output_is_not_found(http, scanner, registered_user, jwt_keys):
    from test_app_scanner import _http
    _app, run = _queued_run(http, scanner)
    other = _http(registered_user("bob"))
    assert other.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/output").status_code == 404


def test_a_run_is_reached_only_through_its_own_app(http, scanner):
    """Runs are nested under their app (v2 step 7): another app's id is a 404 for every
    run route, including the AI explanations, which then never reach the model."""
    _app, run = _queued_run(http, scanner)
    other = _make_app(http, app_name="Second")
    base = f"/api/v2/apps/{other['id']}/runs/{run['id']}"
    assert http.get(base).status_code == 404
    assert http.get(f"{base}/output").status_code == 404
    assert http.post(f"{base}/explain", json={}).status_code == 404
    assert http.post(f"{base}/findings/abc/explain").status_code == 404
    assert http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").status_code == 200


# ---- CORE-64: the board ----------------------------------------------------------

def test_the_board_has_a_card_a_row_per_check_and_more_checks(http, scanner):
    app = _make_app(http)
    board = http.get(f"/api/v2/apps/{app['id']}/board").json()
    assert board["rows"] == [] and [m["id"] for m in board["more"]] == [SCANNER_ID]
    assert board["recommended"] == [SCANNER_ID]
    assert board["overall"].startswith("Not checked yet")
    card = board["app"]["card"]
    assert card["code"] == "Folder on this computer …\\code\\app-a"
    assert "You've confirmed you own it" in card["permission"]

    _enable(http, app["id"])
    board = http.get(f"/api/v2/apps/{app['id']}/board").json()
    row = board["rows"][0]
    assert row["group"] == "code" and row["schedule_line"] == "Weekly · Mon 09:00"
    assert row["next_run_line"].startswith("next: ") and row["result"]["line"] == "Not run yet"
    assert board["more"] == []


def test_a_row_says_what_happened_in_plain_words(http, scanner):
    app, run = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{run['id']}/status", json={"status": "running", "step": "Scanning"})
    row = http.get(f"/api/v2/apps/{app['id']}/board").json()["rows"][0]
    assert row["result"]["state"] == "running" and "Scanning" in row["result"]["line"]
    plugin_call("PUT", f"/scans/{run['id']}/status", json={"status": "failed", "message": "It had no checks."})
    board = http.get(f"/api/v2/apps/{app['id']}/board").json()
    result = board["rows"][0]["result"]
    assert result["state"] == "failed" and result["line"].startswith("⚠️ Couldn't finish")
    assert result["hover"] == "It had no checks."
    assert "exit code" not in result["line"] and "failed" not in result["line"]
    assert "couldn't finish" in board["overall"]


def test_one_scanner_saves_on_its_own(http, scanner):
    app = _make_app(http)
    _enable(http, app["id"])
    path = f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}"
    assert http.put(path, json={"schedule": {"kind": "daily", "time": "07:30"}}).status_code == 200
    row = http.get(f"/api/v2/apps/{app['id']}/board").json()["rows"][0]
    assert row["schedule_line"] == "Daily · 07:30" and row["options"] == {"depth": "Quick"}   # options kept
    assert http.put(path, json={"options": {"depth": "Thorough"}}).status_code == 200
    assert http.get(f"/api/v2/apps/{app['id']}/board").json()["rows"][0]["options"] == {"depth": "Thorough"}
    assert http.put(path, json={"enabled": False}).status_code == 200
    board = http.get(f"/api/v2/apps/{app['id']}/board").json()
    assert board["rows"] == [] and board["more"][0]["id"] == SCANNER_ID


def test_turn_on_the_recommended_checks_starts_them(http, scanner):
    app = _make_app(http)
    answer = http.post(f"/api/v2/apps/{app['id']}/recommended")
    assert answer.status_code == 200 and answer.json()["turned_on"] == 1
    assert answer.json()["runs"][0]["status"] == "queued"
    assert len(scanner.scans()) == 1


def test_run_all_skips_what_is_already_running(http, scanner):
    app, _run = _queued_run(http, scanner)
    answer = http.post(f"/api/v2/apps/{app['id']}/run-all").json()
    assert answer["runs"] == [] and len(scanner.scans()) == 1


# ---- CORE-63 and CORE-60: explanations -------------------------------------------------

@pytest.fixture
def fake_llm(monkeypatch):
    calls = []

    async def ask(prompt_name, values):
        calls.append((prompt_name, values))
        return {"text": "<p><b>What the check did</b></p><p>It looked.</p>", "llm_label": "Fake model"}
    monkeypatch.setattr(scan_explain, "_ask", ask)
    return calls


def _finished_run(http, scanner, **result):
    app, run = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{run['id']}/result",
                json={"findings": [FINDING], "summary": {"high": 1}, **result})
    return app, run


def test_what_happened_is_made_once_and_saved(http, scanner, fake_llm):
    _app, run = _finished_run(http, scanner, output=f"scanning {APP_ANSWERS['code_path']}package-lock.json")
    first = http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={})
    assert first.status_code == 200 and first.json()["llm_label"] == "Fake model"
    again = http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={})
    assert again.status_code == 200 and len(fake_llm) == 1                 # saved, not remade
    assert http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()["explanation"]["text"].startswith("<p>")
    http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={"again": True})
    assert len(fake_llm) == 2


def test_what_happened_sends_no_name_path_or_address(http, scanner, fake_llm):
    output = ("Scanning C:/Users/you/code/app-a/src/index.js\n"
              "/src/package-lock.json\nGET http://host.docker.internal:3000/login\n"
              "https://recipes.example.com/admin\nAKIAIOSFODNN7EXAMPLE")
    _app, run = _finished_run(http, scanner, output=output, message="Checked 1 lockfile.")
    http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={})
    _name, values = fake_llm[0]
    sent = " ".join(str(v) for v in values.values())
    for private in ("Recipe planner", "Users/you", "app-a", "localhost:3000", "host.docker.internal",
                    "recipes.example.com", "AKIAIOSFODNN7EXAMPLE"):
        assert private.lower() not in sent.lower(), private
    assert scan_explain.CODE_FOLDER in values["output"] and scan_explain.APP_ADDRESS in values["output"]
    assert "package-lock.json" in values["findings"] and "Checked 1 lockfile." in values["message"]


def test_what_happened_asks_for_a_paste_ready_prompt(http, scanner, fake_llm):
    # "Paste into your AI agent to fix": named for the app's builder when it's known,
    # a general AI coding agent otherwise.
    app, run = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{run['id']}/result", json={"findings": [FINDING]})
    http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={})
    name, values = fake_llm[-1]
    assert name == "explain-scan-run" and values["agent_place"] == scan_explain.ANY_AGENT
    assert "fix: Upgrade it." in values["findings"]          # the scanner's advice, for the agent
    template = scan_explain.load_prompt("explain-scan-run")["template"]
    assert "Paste into your AI agent to fix" in template and "{agent_place}" in template
    http.put(f"/api/v2/apps/{app['id']}", json={"answers": {**APP_ANSWERS, "builder": "Lovable"}})
    http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={"again": True})
    assert fake_llm[-1][1]["agent_place"] == "Lovable's chat"


def test_running_and_refused_runs_get_no_reading(http, scanner, fake_llm):
    _app, run = _queued_run(http, scanner)
    assert http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={}).json()["detail"]["code"] == "not_finished"
    scanner.scan = {"accepted": False, "code": "busy"}
    app = _make_app(http, app_name="Second app")
    _enable(http, app["id"])
    refused = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run").json()
    assert http.post(f"/api/v2/apps/{refused['app_id']}/runs/{refused['id']}/explain", json={}).json()["detail"]["code"] == "not_started"
    assert fake_llm == []


def test_no_model_set_up_says_so(http, scanner, monkeypatch):
    import llm
    monkeypatch.setattr(llm, "get_llm", lambda _id: {"id": "default", "name": "App Aftercare Default",
                                                      "APIstyle": "openai", "model": ""})
    _app, run = _finished_run(http, scanner)
    answer = http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={})
    assert answer.status_code == 409 and answer.json()["detail"]["code"] == "no_llm"
    # The page still has core's own summary to show.
    summary = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()["plain_summary"]
    assert "1 thing to look at" in summary and "safe" not in summary.lower()


def test_explain_a_finding_adds_the_secret_rule_and_builder_prompt(http, scanner, fake_llm):
    app, run = _queued_run(http, scanner)
    http.put(f"/api/v2/apps/{app['id']}", json={"answers": {**APP_ANSWERS, "builder": "Lovable"}})
    secret = {**FINDING, "title": "Possible AWS access key in code", "rule_id": "aws-access-key-id",
              "location": "src/.env.example:3"}
    plugin_call("PUT", f"/scans/{run['id']}/result", json={"findings": [secret]})
    finding = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()["findings"][0]
    assert http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/findings/{finding['fingerprint']}/explain").status_code == 200
    name, values = fake_llm[-1]
    assert name == "explain-finding"
    assert "Rotate this key now" in values["secret_rule"]
    assert "Lovable" in values["prompt_section"] and values["location"] == ".env.example:3"


def test_explain_routes_need_a_user(scanner):
    from fastapi.testclient import TestClient
    import main
    client = TestClient(main.app)
    assert client.post("/api/v2/apps/a/runs/x/explain", json={}).status_code in (401, 403)
    assert client.get("/api/v2/apps/a/runs/x/output").status_code in (401, 403)


# ---- CORE-71: what's new since the last run ------------------------------------------

OTHER = {**FINDING, "rule_id": "CVE-2", "title": "Another old package"}
THIRD = {**FINDING, "rule_id": "CVE-3", "title": "A third", "location": "src/db.py:4"}


def _second_run(http, app, **result):
    run = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run").json()
    plugin_call("PUT", f"/scans/{run['id']}/result", json={"summary": {"high": 1}, **result})
    return run


def test_new_still_there_and_gone_are_counted_against_the_last_success(http, scanner):
    app, first = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{first['id']}/result", json={"findings": [FINDING, OTHER]})
    # A failed run in between is skipped: it has no findings to compare with.
    failed = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run").json()
    plugin_call("PUT", f"/scans/{failed['id']}/status", json={"status": "failed", "message": "Boom."})
    second = _second_run(http, app, findings=[FINDING, THIRD])
    detail = http.get(f"/api/v2/apps/{second['app_id']}/runs/{second['id']}").json()
    assert detail["previous"]["id"] == first["id"] and detail["previous"]["found"] == 2
    assert detail["comparison"] == {"new": 1, "still": 1, "gone": 1}
    assert [f["rule_id"] for f in detail["gone"]] == ["CVE-2"]
    assert "1 new, 1 still there, 1 no longer reported" in detail["plain_summary"]
    assert "fixed" not in detail["plain_summary"].lower()
    # The failed run has a baseline but nothing to compare.
    failed_detail = http.get(f"/api/v2/apps/{failed['app_id']}/runs/{failed['id']}").json()
    assert failed_detail["comparison"] is None and failed_detail["gone"] == []
    assert "The last check that finished" in failed_detail["plain_summary"]


def test_the_first_run_has_nothing_to_compare(http, scanner):
    _app, run = _finished_run(http, scanner)
    detail = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()
    assert detail["previous"] is None and detail["comparison"] is None and detail["gone"] == []
    assert "Compared with" not in detail["plain_summary"]


def test_a_run_cut_short_claims_nothing_gone(http, scanner):
    app, first = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{first['id']}/result", json={"findings": [FINDING, OTHER]})
    second = _second_run(http, app, findings=[FINDING], truncated=True)
    detail = http.get(f"/api/v2/apps/{second['app_id']}/runs/{second['id']}").json()
    assert detail["comparison"] == {"new": 0, "still": 1, "gone": None} and detail["gone"] == []
    assert "no longer reported" not in detail["plain_summary"]


def test_runs_record_the_options_they_used(http, scanner):
    app, first = _queued_run(http, scanner)
    assert http.get(f"/api/v2/apps/{first['app_id']}/runs/{first['id']}").json()["options"] == {"depth": "Quick"}


def test_what_happened_is_told_what_changed(http, scanner, fake_llm):
    app, first = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{first['id']}/result", json={"findings": [FINDING, OTHER], "scanner_version": "1.0"})
    _enable(http, app["id"], options={"depth": "Thorough"})
    second = _second_run(http, app, findings=[FINDING, THIRD], scanner_version="1.1")
    http.post(f"/api/v2/apps/{second['app_id']}/runs/{second['id']}/explain", json={})
    values = fake_llm[-1][1]
    lines = values["findings"].splitlines()
    assert lines[0].startswith("- [new] ") and "A third" in lines[0]      # new first
    assert lines[1].startswith("- [there last time] ")
    assert "New since then: 1" in values["comparison"] and "No longer reported: 1" in values["comparison"]
    assert "depth was Quick, now Thorough" in values["comparison"]
    assert "was 1.0, now 1.1" in values["comparison"]
    assert "Another old package" in values["gone"] and "fix:" not in values["gone"]
    template = scan_explain.load_prompt("explain-scan-run")["template"]
    assert "{comparison}" in template and "{gone}" in template and "New since the last check" in template


def test_what_happened_without_a_baseline_tags_nothing(http, scanner, fake_llm):
    _app, run = _finished_run(http, scanner)
    http.post(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}/explain", json={})
    values = fake_llm[-1][1]
    assert "[new]" not in values["findings"] and "no earlier finished check" in values["comparison"]
    assert values["gone"] == "(none)"


def test_new_findings_survive_the_cap_and_gone_is_capped(http, scanner, fake_llm):
    app, first = _queued_run(http, scanner)
    old = [{**FINDING, "rule_id": f"OLD-{i}", "title": f"Old {i}"} for i in range(70)]
    plugin_call("PUT", f"/scans/{first['id']}/result", json={"findings": old})
    # A minor new finding behind 55 serious old ones: worst first alone would cut it.
    fresh = {**FINDING, "severity": "low", "rule_id": "NEW-1", "title": "Fresh but minor"}
    second = _second_run(http, app, findings=old[:55] + [fresh])         # 15 gone
    http.post(f"/api/v2/apps/{second['app_id']}/runs/{second['id']}/explain", json={})
    values = fake_llm[-1][1]
    assert values["findings"].splitlines()[0].startswith("- [new] ")
    assert len(values["findings"].splitlines()) == scan_explain.MAX_FINDINGS
    gone_lines = values["gone"].splitlines()
    assert len(gone_lines) == scan_explain.MAX_GONE + 1 and gone_lines[-1] == "- and 5 more"
