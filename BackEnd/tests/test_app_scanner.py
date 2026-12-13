"""My Apps and app-scanner plugins (CORE-56, CORE-57, CORE-58; contract 1.4).

Generic throughout: the scanner here belongs to the "example-plugin" core's docs use,
and offers "example-scanner". Core must work the same whatever a scanner is.
"""

import json

import pytest
from fastapi.testclient import TestClient

from domains.app_health import apps
import main
from domains.app_health import scans
import shared_db
from conftest import API_TOKEN, example_plugin
from domains.app_health import public as app_health
from plugins import app_scanner, delivery, outbox, registry
from plugins.delivery import DeliveryResult
from plugins.service_api import PREFIX

SCANNER_ID = "example-plugin/example-scanner"

APP_ANSWERS = {
    "app_name": "Recipe planner",
    "built_with": ["JavaScript/TypeScript"],
    "code_location": "On this computer",
    "code_path": "C:\\Users\\you\\code\\app-a\\",
    "runs_where": "Both",
    "local_url": "http://localhost:3000",
    "public_url": "https://recipes.example.com",
    "app_kind": "Single-page app (React, Vue, Svelte…)",
    "owner_confirmed": "Yes, I own it or have written permission",
}


def scanner_plugin(**overrides):
    entry = example_plugin(app_scanner={}, api_token_file="example.token")
    entry.pop("subscriptions")
    entry.update(overrides)
    return entry


class FakeScanner:
    """Stands in for delivery.deliver(): answers the scanner calls, records every call."""

    def __init__(self):
        self.catalogue = {"scanners": [{
            "id": "example-scanner", "name": "Example scanner", "category": "Security",
            "summary": "Checks one thing.", "explanation": "What it checks.\n\nWhat it doesn't.",
            "not_checked": "Nothing else.", "needs": ["code"],
            "questions": [{"id": "depth", "type": "selectbox", "question": "How deep?",
                           "options": ["Quick", "Thorough"]}],
            "defaults": {"options": {"depth": "Quick"}, "run_now": True,
                         "schedule": {"kind": "weekly", "time": "09:00", "day": "mon"}},
        }]}
        self.scan = {"accepted": True}
        self.folders = {"folders": [{"name": "C:\\Users\\you\\code", "path": "C:\\Users\\you\\code"}]}
        self.fail = False
        self.calls = []

    def __call__(self, plugin, event, delivery_id, body, timeout_seconds, **kwargs):
        envelope = json.loads(body)
        self.calls.append({"event": event, "envelope": envelope, **kwargs})
        if self.fail:
            return DeliveryResult(False, None, b"", "timeout", 1)
        answer = {"scanner.catalogue": self.catalogue, "scanner.folders": self.folders}.get(event, self.scan)
        return DeliveryResult(True, 200, json.dumps(answer).encode(), None, 1)

    def scans(self):
        return [c["envelope"]["data"] for c in self.calls if c["event"] == "scan.requested"]


@pytest.fixture(autouse=True)
def _fresh():
    main.limiter.reset()
    app_scanner.clear_cache()
    yield
    app_scanner.clear_cache()


@pytest.fixture
def scanner(monkeypatch, plugins_config, registered_user):
    import db_manager
    fake = FakeScanner()
    monkeypatch.setattr(delivery, "deliver", fake)
    state = plugins_config([scanner_plugin()])
    assert state.errors == (), state.errors
    fake.user_id = registered_user()
    db_manager.set_current_user(fake.user_id)
    yield fake
    db_manager.clear_current_user()


def _http(user_id):
    from jwt_utils import create_jwt_token
    client = TestClient(main.app)
    client.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
    return client


@pytest.fixture
def http(scanner, jwt_keys):
    return _http(scanner.user_id)


def plugin_call(method, path, token=API_TOKEN, **kwargs):
    return TestClient(main.app).request(method, PREFIX + path,
                                        headers={"Authorization": f"Bearer {token}"}, **kwargs)


def _make_app(http, **changes):
    answers = {**APP_ANSWERS, **changes}
    response = http.post("/api/v2/apps", json={"answers": answers})
    assert response.status_code == 200, response.text
    return response.json()


def _enable(http, app_id, **entry):
    body = {"scanner": SCANNER_ID, "enabled": True, "options": {"depth": "Quick"}, "run_now": False,
            "schedule": {"kind": "weekly", "time": "09:00", "day": "mon"}, **entry}
    response = http.put(f"/api/v2/apps/{app_id}/scanners", json={"scanners": [body]})
    assert response.status_code == 200, response.text
    return response.json()


def _outbox(event):
    with shared_db.connection() as conn:
        return conn.execute("SELECT plugin FROM plugin_outbox WHERE event = ?", (event,)).fetchall()


# ---- plugins.yaml -------------------------------------------------------------

def test_scanner_only_plugin_gets_the_app_events_implicitly(plugins_config):
    state = plugins_config([scanner_plugin()])
    assert state.errors == ()
    plugin = state.plugins[0]
    assert plugin.app_scanner is not None
    assert {s.event for s in plugin.subscriptions} == {"app.scanner.configured", "app.scanner.removed",
                                                        "app.deleted"}
    assert registry.get_app_scanners() == [plugin]


@pytest.mark.parametrize("entry, fragment", [
    (scanner_plugin(app_scanner={"x": 1}), "app_scanner has unknown keys"),
    (scanner_plugin(app_scanner="on"), "app_scanner must be a mapping"),
    ({k: v for k, v in scanner_plugin().items() if k != "api_token_file"}, "app_scanner needs an api_token_file"),
    (example_plugin(subscriptions=[{"event": "app.deleted", "mode": "async"}]), "declare app_scanner instead"),
    (example_plugin(subscriptions=[{"event": "scan.requested", "mode": "sync"}]), "declare app_scanner instead"),
])
def test_bad_app_scanner_config_is_a_config_error(plugins_config, entry, fragment):
    state = plugins_config([entry])
    assert any(fragment in e for e in state.errors), state.errors


# ---- off by default -------------------------------------------------------------

def test_without_a_scanner_plugin_my_apps_is_unavailable(registered_user, jwt_keys):
    http = _http(registered_user())
    # A-008, GEN-API-008: an area that's off is 404 everywhere; Web asks /api/v2/features.
    assert http.get("/api/v2/features").json()["app_health"] is False
    assert http.get("/api/v2/apps").status_code == 404
    assert http.post("/api/v2/apps", json={"answers": APP_ANSWERS}).status_code == 404
    assert http.get("/api/v2/scanners").status_code == 404


# ---- apps (CORE-56) ---------------------------------------------------------------

def test_create_list_and_target(http, scanner):
    app = _make_app(http)
    assert app["answers"]["code_path"] == "C:\\Users\\you\\code\\app-a"   # trailing separator gone
    listing = http.get("/api/v2/apps").json()
    assert listing["available"] is True
    assert [a["name"] for a in listing["apps"]] == ["Recipe planner"]
    target = apps.build_target(app["answers"])
    assert target == {"code": {"kind": "local_path", "value": "C:\\Users\\you\\code\\app-a"},
                      "urls": {"local": "http://localhost:3000", "public": "https://recipes.example.com"},
                      "app_kind": "spa", "api_spec_url": None, "owner_confirmed": True}


@pytest.mark.parametrize("changes, fragment", [
    ({"app_name": ""}, "please answer App name"),
    ({"app_name": "x" * 81}, "at most 80"),
    ({"code_path": "code/app"}, "must be a full path"),
    ({"code_path": "/home/you/../etc"}, "mustn't contain '..'"),
    ({"public_url": "http://recipes.example.com"}, "Public address must start with https://"),
    ({"local_url": "http://user:pw@localhost:3000"}, "username or password"),
    ({"code_location": "Somewhere"}, "isn't one of the choices"),
])
def test_validation_names_the_question(http, scanner, changes, fragment):
    response = http.post("/api/v2/apps", json={"answers": {**APP_ANSWERS, **changes}})
    assert response.status_code == 422
    assert any(fragment in p for p in response.json()["detail"]["problems"]), response.json()


def test_answers_that_no_longer_apply_are_dropped(http, scanner):
    app = _make_app(http, code_location="In a public git repository",
                    code_git_url="https://github.com/you/app")
    assert "code_path" not in app["answers"]
    assert apps.build_target(app["answers"])["code"] == {"kind": "git_url", "value": "https://github.com/you/app"}


def test_names_are_unique_and_apps_are_capped(http, scanner, monkeypatch):
    _make_app(http)
    again = http.post("/api/v2/apps", json={"answers": APP_ANSWERS})
    assert again.status_code == 422 and "already have an app" in again.text
    monkeypatch.setattr(apps, "MAX_APPS", 1)
    over = http.post("/api/v2/apps", json={"answers": {**APP_ANSWERS, "app_name": "Second"}})
    assert over.status_code == 422 and "up to 1 apps" in over.text


def test_another_users_app_is_not_found(http, scanner, registered_user, jwt_keys):
    app = _make_app(http)
    other = _http(registered_user("bob"))
    assert other.get(f"/api/v2/apps/{app['id']}").status_code == 404
    assert other.get("/api/v2/apps").json()["apps"] == []


def test_list_valued_conditions():
    import question_sets
    assert question_sets.condition_holds({"field": "a", "value": ["x", "y"]}, {"a": "y"})
    assert not question_sets.condition_holds({"field": "a", "value": ["x", "y"]}, {"a": "z"})
    assert question_sets.condition_holds({"field": "a", "value": "x"}, {"a": "x"})


# ---- the catalogue and settings (CORE-57) ----------------------------------------

def test_catalogue_is_cached_and_cleaned(http, scanner):
    scanner.catalogue["scanners"][0]["name"] = "Example <b>scanner</b>\nsecond line"
    first = http.get("/api/v2/scanners").json()["scanners"]
    http.get("/api/v2/scanners")
    assert sum(1 for c in scanner.calls if c["event"] == "scanner.catalogue") == 1
    assert first[0]["id"] == SCANNER_ID
    assert "\n" not in first[0]["name"]
    assert first[0]["explanation"] == "What it checks.\n\nWhat it doesn't."


def test_unreachable_plugin_means_no_scanners(http, scanner):
    scanner.fail = True
    assert http.get("/api/v2/scanners").json()["scanners"] == []


def test_needs_block_a_scanner(http, scanner):
    app = _make_app(http, code_location="I don't have the code")
    rows = http.get(f"/api/v2/apps/{app['id']}/scanners").json()["scanners"]
    assert rows[0]["blocked"].startswith("Needs the app's code")
    response = http.put(f"/api/v2/apps/{app['id']}/scanners",
                        json={"scanners": [{"scanner": SCANNER_ID, "enabled": True}]})
    assert response.status_code == 422


def test_saving_writes_the_schedule_index_and_events_without_answers(http, scanner):
    app = _make_app(http)
    _enable(http, app["id"])
    with shared_db.connection() as conn:
        rows = conn.execute("SELECT user_id, app_id, plugin, scanner FROM app_scanner_schedules").fetchall()
        envelopes = conn.execute("SELECT event FROM plugin_outbox").fetchall()
    assert rows == [(scanner.user_id, app["id"], "example-plugin", "example-scanner")]
    assert [e[0] for e in envelopes] == ["app.scanner.configured"]
    # Turning it off removes the schedule and says so.
    http.put(f"/api/v2/apps/{app['id']}/scanners", json={"scanners": [{"scanner": SCANNER_ID, "enabled": False}]})
    with shared_db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM app_scanner_schedules").fetchone()[0] == 0
    assert len(_outbox("app.scanner.removed")) == 1


def test_a_scanner_no_longer_offered_can_be_switched_off(http, scanner):
    app = _make_app(http)
    _enable(http, app["id"])
    scanner.catalogue["scanners"] = []          # the plugin stopped offering it
    app_scanner.clear_cache()
    row = http.get(f"/api/v2/apps/{app['id']}/scanners").json()["scanners"][0]
    assert row["available"] is False and row["setting"]["enabled"] is True
    # It can't be switched on...
    on = http.put(f"/api/v2/apps/{app['id']}/scanners", json={"scanners": [{"scanner": SCANNER_ID, "enabled": True}]})
    assert on.status_code == 422
    # ...but it can be switched off, which stops its schedule and tells its plugin.
    off = http.put(f"/api/v2/apps/{app['id']}/scanners", json={"scanners": [{"scanner": SCANNER_ID, "enabled": False}]})
    assert off.status_code == 200, off.text
    with shared_db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM app_scanner_schedules").fetchone()[0] == 0
    assert len(_outbox("app.scanner.removed")) == 1
    row = off.json()["scanners"][0]
    assert row["available"] is False and row["setting"]["enabled"] is False
    assert row["setting"]["options"] == {"depth": "Quick"}          # kept in case it comes back
    assert row["setting"]["schedule"]["kind"] == "weekly"


def test_options_are_validated_against_the_plugins_questions(http, scanner):
    app = _make_app(http)
    response = http.put(f"/api/v2/apps/{app['id']}/scanners", json={"scanners": [
        {"scanner": SCANNER_ID, "enabled": True, "options": {"depth": "Deepest"}}]})
    assert response.status_code == 422 and "isn't one of the choices" in response.text
    response = http.put(f"/api/v2/apps/{app['id']}/scanners", json={"scanners": [
        {"scanner": SCANNER_ID, "enabled": True, "schedule": {"kind": "weekly", "time": "25:00", "day": "mon"}}]})
    assert response.status_code == 422 and "needs a time" in response.text


# ---- runs (CORE-58) -----------------------------------------------------------------

def test_run_now_sends_the_current_target(http, scanner):
    app = _make_app(http)
    _enable(http, app["id"])
    run = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run").json()
    assert run["status"] == "queued"
    sent = scanner.scans()[-1]
    assert sent["target"]["code"]["value"] == "C:\\Users\\you\\code\\app-a"
    assert sent["options"] == {"depth": "Quick"}
    # Change the folder: the next run carries the new one.
    http.put(f"/api/v2/apps/{app['id']}", json={"answers": {**APP_ANSWERS, "code_path": "C:\\Users\\you\\code\\app-b"}})
    http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run")
    assert scanner.scans()[-1]["target"]["code"]["value"] == "C:\\Users\\you\\code\\app-b"


def test_save_with_run_now_starts_a_run(http, scanner):
    app = _make_app(http)
    result = _enable(http, app["id"], run_now=True)
    assert [r["status"] for r in result["runs"]] == ["queued"]


@pytest.mark.parametrize("answer, status, fragment", [
    ({"accepted": False, "code": "target_not_allowed", "message": "That folder isn't allowed."},
     "refused", "That folder isn't allowed."),
    ({"accepted": False, "code": "busy"}, "refused", "queue is full"),
    (None, "failed", "didn't answer"),
])
def test_refusals_and_no_answer(http, scanner, answer, status, fragment):
    app = _make_app(http)
    _enable(http, app["id"])  # the catalogue is cached from here on
    if answer is None:
        scanner.fail = True   # so only the scan call fails
    else:
        scanner.scan = answer
    run = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run").json()
    assert run["status"] == status and fragment in run["message"]


def test_run_now_needs_the_scanner_turned_on(http, scanner):
    app = _make_app(http)
    response = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run")
    assert response.status_code == 409


def _queued_run(http, scanner):
    app = _make_app(http)
    _enable(http, app["id"])
    run = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run").json()
    return app, run


FINDING = {"severity": "high", "title": "Old package", "location": "package-lock.json:10",
           "rule_id": "CVE-1", "fix": "Upgrade it.", "reference_url": "https://example.com/cve-1"}


def test_plugin_reports_progress_and_result(http, scanner):
    app, run = _queued_run(http, scanner)
    assert plugin_call("PUT", f"/scans/{run['id']}/status", json={"status": "running"}).status_code == 200
    result = {"summary": {"high": 2}, "findings": [FINDING, {**FINDING, "location": "package-lock.json:99"}],
              "scanner_version": "1.0"}
    answer = plugin_call("PUT", f"/scans/{run['id']}/result", json=result)
    assert answer.status_code == 200 and answer.json()["status"] == "succeeded"
    detail = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()
    # Same rule, same file, different line: one finding, "(2 places)".
    assert len(detail["findings"]) == 1
    assert detail["findings"][0]["location"].endswith("(2 places)")
    assert detail["findings"][0]["new"] is False   # nothing earlier to compare with
    # Finished runs can't change.
    assert plugin_call("PUT", f"/scans/{run['id']}/status", json={"status": "failed"}).status_code == 409
    listing = http.get("/api/v2/apps").json()["apps"][0]
    assert listing["worst_open_severity"] == "high"


def test_new_findings_are_marked_against_the_previous_success(http, scanner):
    app, first = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{first['id']}/result", json={"findings": [FINDING]})
    second = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run").json()
    plugin_call("PUT", f"/scans/{second['id']}/result",
                json={"findings": [FINDING, {**FINDING, "rule_id": "CVE-2", "title": "Another"}]})
    findings = http.get(f"/api/v2/apps/{second['app_id']}/runs/{second['id']}").json()["findings"]
    assert {f["rule_id"]: f["new"] for f in findings} == {"CVE-1": False, "CVE-2": True}


def test_findings_caps_and_shape(http, scanner):
    _app, run = _queued_run(http, scanner)
    too_many = {"findings": [{**FINDING, "rule_id": f"R{i}"} for i in range(501)]}
    assert plugin_call("PUT", f"/scans/{run['id']}/result", json=too_many).status_code == 413
    bad = {"findings": [{**FINDING, "title": "x" * 201}]}
    assert plugin_call("PUT", f"/scans/{run['id']}/result", json=bad).status_code == 422


def test_reference_urls_must_be_https(http, scanner):
    _app, run = _queued_run(http, scanner)
    plugin_call("PUT", f"/scans/{run['id']}/result",
                json={"findings": [{**FINDING, "reference_url": "javascript:alert(1)"}]})
    assert http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()["findings"][0]["reference_url"] is None


def test_another_plugins_run_is_not_found(http, scanner, plugins_config):
    _app, run = _queued_run(http, scanner)
    plugins_config([scanner_plugin(), scanner_plugin(name="other", api_token_file="other.token")],
                   secrets={"other.token": "o" * 40})
    response = plugin_call("PUT", f"/scans/{run['id']}/status", token="o" * 40, json={"status": "running"})
    assert response.status_code == 404


def test_non_scanner_plugins_are_refused(plugins_config, shared_db_path):
    plugins_config([example_plugin(api_token_file="example.token")])
    assert plugin_call("GET", "/app-scanner/schedules").status_code == 403


def _past_the_stuck_limit(monkeypatch):
    import time
    real = time.time
    monkeypatch.setattr(scans.time, "time", lambda: real() + scans.STUCK_AFTER_SECONDS + 60)


def _is_stuck_failure(http, run):
    detail = http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()
    return detail["status"] == "failed" and detail["message"] == scans.STUCK_MESSAGE


def test_reading_a_stuck_run_leaves_it_alone(http, scanner, monkeypatch):
    """GETs are pure (L-18, APP-FR-004): reads used to fail stuck runs and commit."""
    app, run = _queued_run(http, scanner)
    _past_the_stuck_limit(monkeypatch)
    for path in (f"/api/v2/apps/{run['app_id']}/runs/{run['id']}", f"/api/v2/apps/{app['id']}/runs",
                 f"/api/v2/apps/{app['id']}/results", f"/api/v2/apps/{app['id']}/board", "/api/v2/apps"):
        assert http.get(path).status_code == 200, path
    assert http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").json()["status"] == "queued"


def test_a_new_run_fails_the_stuck_one_first(http, scanner, monkeypatch):
    app, run = _queued_run(http, scanner)
    _past_the_stuck_limit(monkeypatch)
    response = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run")
    assert response.status_code == 200, response.text
    assert _is_stuck_failure(http, run)


def test_run_all_restarts_a_stuck_scanner(http, scanner, monkeypatch):
    """The board no longer expires runs, so Run all does it before deciding what's running."""
    app, run = _queued_run(http, scanner)
    _past_the_stuck_limit(monkeypatch)
    started = http.post(f"/api/v2/apps/{app['id']}/run-all").json()["runs"]
    assert any(r.get("id") and r["id"] != run["id"] for r in started), started
    assert _is_stuck_failure(http, run)


def test_the_background_job_fails_stuck_runs(http, scanner, monkeypatch):
    app, run = _queued_run(http, scanner)
    assert app_health.expire_stuck_runs() == 0          # not stuck yet
    _past_the_stuck_limit(monkeypatch)
    assert app_health.expire_stuck_runs() == 1
    assert _is_stuck_failure(http, run)
    assert app_health.expire_stuck_runs() == 0          # already failed


def test_the_background_job_rides_the_outbox_loop():
    assert any(name == "scan-run expiry" and fn is app_health.expire_stuck_runs
               for name, _every, fn, _last in outbox._PERIODIC)


def test_retention_keeps_the_newest_runs(http, scanner, monkeypatch):
    monkeypatch.setattr(scans, "RETAINED_RUNS", 2)
    app = _make_app(http)
    _enable(http, app["id"])
    ids = []
    for _ in range(3):
        run = http.post(f"/api/v2/apps/{app['id']}/scanners/{SCANNER_ID}/run").json()
        plugin_call("PUT", f"/scans/{run['id']}/result", json={"findings": []})
        ids.append(run["id"])
    runs = http.get(f"/api/v2/apps/{app['id']}/runs").json()["runs"]
    assert len(runs) == 2 and ids[0] not in {r["id"] for r in runs}
    with shared_db.connection() as conn:
        assert conn.execute("SELECT 1 FROM scan_run_index WHERE run_id = ?", (ids[0],)).fetchone() is None


# ---- scheduled runs and schedules -----------------------------------------------------

def test_scheduled_run_answers_only_while_scheduled(http, scanner):
    app = _make_app(http)
    _enable(http, app["id"])
    path = f"/users/{scanner.user_id}/apps/{app['id']}/scanners/example-scanner/scans"
    answer = plugin_call("POST", path, json={"trigger": "schedule"})
    assert answer.status_code == 200
    body = answer.json()
    assert body["target"]["code"]["value"] == "C:\\Users\\you\\code\\app-a"
    runs = http.get(f"/api/v2/apps/{app['id']}/runs").json()["runs"]
    assert runs[0]["trigger"] == "schedule"
    _enable(http, app["id"], schedule={"kind": "off"})
    assert plugin_call("POST", path, json={"trigger": "schedule"}).status_code == 404


def test_schedules_route_pages_this_plugins_schedules(http, scanner):
    for name in ("A", "B", "C"):
        app = _make_app(http, app_name=name)
        _enable(http, app["id"])
    first = plugin_call("GET", "/app-scanner/schedules?limit=2").json()
    assert len(first["schedules"]) == 2 and first["next_cursor"]
    rest = plugin_call("GET", f"/app-scanner/schedules?limit=2&cursor={first['next_cursor']}").json()
    assert len(rest["schedules"]) == 1 and rest["next_cursor"] is None


def test_deleting_an_app_cleans_up_and_tells_the_plugin(http, scanner):
    app, run = _queued_run(http, scanner)
    assert http.delete(f"/api/v2/apps/{app['id']}").status_code == 200
    with shared_db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM app_scanner_schedules").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM scan_run_index").fetchone()[0] == 0
    assert len(_outbox("app.deleted")) == 1
    assert http.get(f"/api/v2/apps/{run['app_id']}/runs/{run['id']}").status_code == 404


# ---- fingerprints ----------------------------------------------------------------------

@pytest.mark.parametrize("a, b", [
    ("src/App.tsx:10", "SRC\\app.tsx:42"),
    ("src/app.tsx:10:5", "src/app.tsx"),
    ("https://x.example.com/login?next=1#top", "https://x.example.com/login"),
])
def test_fingerprints_ignore_what_moves(a, b):
    assert scans.fingerprint("s", "R1", a) == scans.fingerprint("s", "R1", b)


def test_fingerprints_differ_by_rule_and_scanner():
    assert scans.fingerprint("s", "R1", "a.py") != scans.fingerprint("s", "R2", "a.py")
    assert scans.fingerprint("s", "R1", "a.py") != scans.fingerprint("t", "R1", "a.py")


# ---- 📁 Browse… (scanner.folders, contract 2.1, CORE-70) ----------------------------------

def test_folders_lists_the_plugins_roots(http, scanner):
    response = http.get("/api/v2/app-folders")
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True and body["path"] is None
    assert body["folders"] == [{"name": "C:\\Users\\you\\code", "path": "C:\\Users\\you\\code"}]
    call = [c for c in scanner.calls if c["event"] == "scanner.folders"][-1]
    assert call["envelope"]["data"] == {"user_id": scanner.user_id, "path": None}


def test_folders_passes_the_path_and_drops_paths_the_survey_would_refuse(http, scanner):
    scanner.folders = {"folders": [
        {"name": "app-a", "path": "C:\\Users\\you\\code\\app-a"},
        {"name": "relative", "path": "code/app-b"},
        {"name": "escape", "path": "C:\\Users\\you\\..\\secret"},
        {"name": "control", "path": "C:\\Users\\you\\code\\a\x07b"},
        {"name": "*bold* [x](https://e.example)", "path": "C:\\Users\\you\\code\\odd"},
        "not an object",
    ], "parent": "C:\\Users\\you", "truncated": False}
    body = http.get("/api/v2/app-folders", params={"path": "C:\\Users\\you\\code"}).json()
    assert [f["path"] for f in body["folders"]] == ["C:\\Users\\you\\code\\app-a",
                                                   "C:\\Users\\you\\code\\odd"]
    assert body["parent"] == "C:\\Users\\you" and body["path"] == "C:\\Users\\you\\code"
    call = [c for c in scanner.calls if c["event"] == "scanner.folders"][-1]
    assert call["envelope"]["data"]["path"] == "C:\\Users\\you\\code"


def test_folders_refuses_a_bad_path_without_asking_the_plugin(http, scanner):
    body = http.get("/api/v2/app-folders", params={"path": "code/../etc"}).json()
    assert body["folders"] == [] and "full path" in body["message"]
    assert not [c for c in scanner.calls if c["event"] == "scanner.folders"]


def test_folders_caps_the_list(http, scanner):
    scanner.folders = {"folders": [{"name": f"f{i}", "path": f"/home/you/code/f{i}"}
                                   for i in range(app_scanner.MAX_FOLDERS + 5)]}
    body = http.get("/api/v2/app-folders", params={"path": "/home/you/code"}).json()
    assert len(body["folders"]) == app_scanner.MAX_FOLDERS and body["truncated"] is True


def test_folders_shows_the_plugins_refusal(http, scanner):
    scanner.folders = {"folders": [], "message": "That folder isn't inside the allowed folders."}
    body = http.get("/api/v2/app-folders", params={"path": "/elsewhere"}).json()
    assert body["folders"] == [] and body["message"] == "That folder isn't inside the allowed folders."


@pytest.mark.parametrize("answer", [{"ok": True}, None])
def test_folders_unavailable_from_an_older_or_silent_plugin(http, scanner, answer):
    if answer is None:
        scanner.fail = True
    else:
        scanner.folders = answer
    body = http.get("/api/v2/app-folders").json()
    assert body["available"] is False and body["folders"] == []
    assert body["message"] == app_scanner.NO_FOLDERS


def test_folders_is_not_found_without_a_scanner_plugin(registered_user, jwt_keys):
    assert _http(registered_user()).get("/api/v2/app-folders").status_code == 404


def test_the_folder_question_offers_browse(http, scanner):
    pages = http.get("/api/v2/questionnaires/app").json()["pages"]
    questions = {q["id"]: q for page in pages for q in page["questions"]}
    assert questions["code_path"]["browse"] == "folders"
    assert "browse" not in questions["code_git_url"]
