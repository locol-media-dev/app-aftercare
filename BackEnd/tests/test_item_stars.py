"""CORE-44: starred post ideas and the recently worked-on list."""

import uuid

import pytest
from fastapi import HTTPException

import item_stars
from db_manager import get_db_connection
from project_brainstorming_ideas import (
    get_project_brainstorm_ideas,
    save_project_brainstorm_ideas,
)


def _idea(idea_id, title=None):
    return {"id": idea_id, "title": title or f"Idea {idea_id}", "description": "d",
            "content_type": "story", "platform": "Blog", "goal": "g"}


def _ideas(project_id, *ids):
    save_project_brainstorm_ideas(project_id, [_idea(i) for i in ids])


def _history(project_id, item_id, when, raw_output="<p>draft</p>"):
    """A query_history row at a fixed time, so ordering doesn't depend on the clock."""
    conn = get_db_connection()
    conn.execute(
        "INSERT INTO query_history (id, project_id, item_id, raw_output, query_datetime) "
        "VALUES (?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), project_id, item_id, raw_output, when),
    )
    conn.commit()
    conn.close()


def _starred(project_id):
    return {i["id"]: i["idea_data"]["starred"] for i in get_project_brainstorm_ideas(project_id)}


def test_star_and_unstar_is_idempotent(user_db):
    _ideas("p1", "a", "b")
    first = item_stars.set_star("p1", "a", True)
    again = item_stars.set_star("p1", "a", True)
    assert first["starred"] and again["starred"]
    # Starring twice keeps the original time, so it doesn't jump to the top.
    assert first["starred_at"] == again["starred_at"]
    assert _starred("p1") == {"a": True, "b": False}

    assert item_stars.set_star("p1", "a", False) == {"starred": False, "starred_at": None}
    assert item_stars.set_star("p1", "a", False)["starred"] is False
    assert _starred("p1") == {"a": False, "b": False}


def test_unknown_idea_is_404(user_db):
    _ideas("p1", "a")
    with pytest.raises(HTTPException) as err:
        item_stars.set_star("p1", "missing", True)
    assert err.value.status_code == 404
    # The same id under another project doesn't exist either.
    with pytest.raises(HTTPException):
        item_stars.set_star("p2", "a", True)


def test_star_survives_a_replace_all_save_that_keeps_the_idea(user_db):
    _ideas("p1", "a", "b")
    item_stars.set_star("p1", "a", True)
    # Web resaves the list it loaded before the star - no 'starred' in it.
    _ideas("p1", "a", "b")
    assert _starred("p1")["a"] is True


def test_star_overlay_is_never_stored_in_the_idea(user_db):
    _ideas("p1", "a")
    item_stars.set_star("p1", "a", True)
    # A client sending the overlay back must not turn it into idea data.
    sent = _idea("a")
    sent["starred"] = True
    save_project_brainstorm_ideas("p1", [sent])
    item_stars.set_star("p1", "a", False)
    assert _starred("p1")["a"] is False


def test_star_goes_when_the_save_drops_the_idea(user_db):
    _ideas("p1", "a", "b")
    item_stars.set_star("p1", "a", True)
    item_stars.set_star("p1", "b", True)
    _ideas("p1", "b")                      # Web deleting "a" by resaving
    assert item_stars.starred_ids("p1").keys() == {"b"}
    save_project_brainstorm_ideas("p1", [])  # Clear Strategic Response
    assert item_stars.starred_ids("p1") == {}


def test_single_delete_helper(user_db):
    _ideas("p1", "a")
    item_stars.set_star("p1", "a", True)
    conn = get_db_connection()
    item_stars.delete_star(conn.cursor(), "p1", "a")
    conn.commit()
    conn.close()
    assert item_stars.starred_ids("p1") == {}


def test_orphan_star_is_never_returned(user_db):
    _ideas("p1", "a")
    conn = get_db_connection()
    conn.execute("INSERT INTO item_stars VALUES ('p1', 'ghost', '2026-01-01T00:00:00')")
    conn.commit()
    conn.close()
    assert item_stars.working_items()["starred"] == []


def test_recent_comes_from_history_and_leaves_out_starred(user_db):
    _ideas("p1", "a", "b", "c", "d")
    _history("p1", "a", "2026-11-01T10:00:00")
    _history("p1", "b", "2026-11-03T10:00:00")
    _history("p1", "c", "2026-11-02T10:00:00")
    _history("p1", "c", "2026-11-04T10:00:00")   # newest activity on c
    _history("p1", "ghost", "2026-11-05T10:00:00")  # idea no longer exists
    item_stars.set_star("p1", "b", True)

    result = item_stars.working_items(recent_limit=5)
    assert [i["idea_id"] for i in result["starred"]] == ["b"]
    assert [i["idea_id"] for i in result["recent"]] == ["c", "a"]
    assert result["recent"][0]["last_activity_at"] == "2026-11-04T10:00:00"
    assert result["recent"][0]["has_draft"] is True
    # "d" has no draft activity, so it is never recent - starring is how to keep it.
    assert "d" not in {i["idea_id"] for i in result["recent"]}


def test_a_web_save_does_not_make_ideas_recent(user_db):
    """Guards against using create_datetime, which every replace-all save restamps."""
    _ideas("p1", "a", "b")
    _history("p1", "a", "2026-11-01T10:00:00")
    _ideas("p1", "a", "b")
    assert [i["idea_id"] for i in item_stars.working_items()["recent"]] == ["a"]


def test_recent_limit_and_clamp(user_db, monkeypatch):
    _ideas("p1", *"abcdefg")
    for n, idea_id in enumerate("abcdefg"):
        _history("p1", idea_id, f"2026-11-0{n + 1}T10:00:00")
    assert len(item_stars.working_items()["recent"]) == 5
    assert len(item_stars.working_items(recent_limit=2)["recent"]) == 2
    assert item_stars.clamp_recent_limit(0) == 1
    assert item_stars.clamp_recent_limit(500) == item_stars.MAX_RECENT_LIMIT
    monkeypatch.setenv("AFTERCARE_RECENT_ITEMS_LIMIT", "3")
    assert len(item_stars.working_items()["recent"]) == 3
    monkeypatch.setenv("AFTERCARE_RECENT_ITEMS_LIMIT", "nonsense")
    assert item_stars.recent_limit_default() == item_stars.DEFAULT_RECENT_LIMIT


def test_empty_account(user_db):
    assert item_stars.working_items() == {"starred": [], "recent": [], "truncated": False}


def test_entries_carry_project_name(user_db):
    from models import DropDownItem
    from buttons_handler import persist_projects
    persist_projects([DropDownItem(id="p1", name="Bakery campaign")])
    _ideas("p1", "a")
    item_stars.set_star("p1", "a", True)
    entry = item_stars.working_items()["starred"][0]
    assert entry["project_name"] == "Bakery campaign"
    assert entry["title"] == "Idea a" and entry["platform"] == "Blog"
