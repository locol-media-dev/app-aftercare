"""CORE-47: the screen a user lands on after logging in. CORE-46: the Hot List mirrors MCP."""

import pytest
from fastapi.testclient import TestClient

import db_manager
import main
from fastapi import HTTPException

from domains.identity import public as identity
from domains.campaigns import repository as campaign_store
from drafting_helpers import store_ideas


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    main.limiter.reset()


@pytest.fixture
def client(registered_user, jwt_keys):
    from jwt_utils import create_jwt_token

    def make(username="alice"):
        user_id = registered_user(username=username)
        http = TestClient(main.app)
        http.user_id = user_id
        http.headers.update({"Authorization": f"Bearer {create_jwt_token(user_id)}"})
        return http

    return make


def test_home_until_chosen(user_db):
    assert identity.get_start_page() == {"start_page": "home"}


def test_choose_and_read_back(user_db):
    assert identity.set_start_page("hot_list") == {"start_page": "hot_list"}
    assert identity.get_start_page() == {"start_page": "hot_list"}
    assert identity.set_start_page("home") == {"start_page": "home"}
    assert identity.get_start_page() == {"start_page": "home"}


def test_module_refuses_unknown_pages(user_db):
    with pytest.raises(HTTPException) as err:
        identity.set_start_page("https://example.com")
    assert err.value.status_code == 422
    assert identity.get_start_page() == {"start_page": "home"}


def test_a_bad_stored_value_reads_as_home(user_db):
    """A hand-edited row, or one from a later version, can only ever mean Home."""
    conn = db_manager.get_db_connection()
    conn.execute("INSERT INTO user_settings (key, value) VALUES ('start_page', '/configManager')")
    conn.commit()
    conn.close()
    assert identity.get_start_page() == {"start_page": "home"}


def test_routes_round_trip(client):
    http = client()
    assert http.get("/api/v2/account/start-page").json() == {"start_page": "home"}
    response = http.put("/api/v2/account/start-page", json={"start_page": "hot_list"})
    assert response.status_code == 200 and response.json() == {"start_page": "hot_list"}
    assert http.get("/api/v2/account/start-page").json() == {"start_page": "hot_list"}


@pytest.mark.parametrize("value", ["settings", "", "HOT_LIST", None, "https://evil.example"])
def test_route_refuses_anything_else(client, value):
    http = client()
    http.put("/api/v2/account/start-page", json={"start_page": "hot_list"})
    assert http.put("/api/v2/account/start-page", json={"start_page": value}).status_code == 422
    assert http.get("/api/v2/account/start-page").json() == {"start_page": "hot_list"}


def test_routes_need_a_session():
    http = TestClient(main.app)
    assert http.get("/api/v2/account/start-page").status_code in (401, 403)
    assert http.put("/api/v2/account/start-page", json={"start_page": "home"}).status_code in (401, 403)


def test_each_user_has_their_own(client):
    alice, bob = client("alice"), client("bob")
    alice.put("/api/v2/account/start-page", json={"start_page": "hot_list"})
    assert bob.get("/api/v2/account/start-page").json() == {"start_page": "home"}
    assert alice.get("/api/v2/account/start-page").json() == {"start_page": "hot_list"}


def test_hot_list_shows_what_catch_me_up_shows(mcp, monkeypatch):
    """CORE-46: the Hot List reads GET /api/v2/working-list with no recent; that has
    to stay the same pair of lists get_overview hands an assistant."""
    from jwt_utils import create_jwt_token

    monkeypatch.setenv("AFTERCARE_RECENT_ITEMS_LIMIT", "2")
    with db_manager.user_context(mcp.user_id):
        store_ideas("p1", [
            {"id": i, "title": f"Idea {i}", "description": "d", "content_type": "story",
             "platform": "Blog", "goal": "g"} for i in ("a", "b", "c", "d")
        ])
        from drafting_helpers import insert_version
        for n, item in enumerate(("a", "b", "c", "d")):
            insert_version("p1", item, f"2026-11-0{n + 1}T10:00:00", "<p>x</p>")
        campaign_store.set_star("p1", "b", True)

    rest = mcp.http.get("/api/v2/working-list",
                        headers={"Authorization": f"Bearer {create_jwt_token(mcp.user_id)}"})
    assert rest.status_code == 200
    overview = mcp.call("get_overview")
    assert rest.json()["starred"] == overview["starred"]
    assert rest.json()["recent"] == overview["recent"]
    assert [r["idea_id"] for r in overview["recent"]] == ["d", "c"]
