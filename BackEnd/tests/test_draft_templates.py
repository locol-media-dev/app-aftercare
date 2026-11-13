"""CORE-28: drafting template per channel, generic fallback, safe placeholder filling."""

import asyncio

import pytest
from fastapi import HTTPException

import config_manager
from db_manager import get_db_connection
from models import PromptConfig, PromptConfigUpdate
from prompt import (fill_draft_template, resolve_draft_template,
                    unsafe_template_fields)


def _add_prompt(prompt_id, tags, template="T {Title}", name=None):
    conn = get_db_connection()
    conn.execute("INSERT INTO prompts (id, name, template) VALUES (?, ?, ?)",
                 (prompt_id, name or prompt_id, template))
    for tag in tags:
        conn.execute("INSERT INTO prompt_tags (prompt_id, tag) VALUES (?, ?)", (prompt_id, tag))
    conn.commit()
    conn.close()


def _add_channel(channel_id, name):
    conn = get_db_connection()
    conn.execute("INSERT INTO channels (id, name) VALUES (?, ?)", (channel_id, name))
    conn.commit()
    conn.close()


def _delete_tag(tag):
    conn = get_db_connection()
    conn.execute("DELETE FROM prompt_tags WHERE tag = ?", (tag,))
    conn.commit()
    conn.close()


def test_matches_channel_template_case_insensitively(user_db):
    _add_channel("mastodon", "Mastodon")
    _add_prompt("md", ["platform:Mastodon"])
    row, fallback = resolve_draft_template("mastodon")
    assert row["id"] == "md" and fallback is False


def test_matches_by_channel_id_after_a_rename(user_db):
    _add_channel("mastodon", "Mastodon Social")       # renamed; tag still uses the id
    _add_prompt("md", ["platform:mastodon"])
    row, fallback = resolve_draft_template("Mastodon Social")
    assert row["id"] == "md" and fallback is False


def test_seeded_channel_uses_its_primary_template(user_db):
    row, fallback = resolve_draft_template("LinkedIn")
    assert row["id"] == "projectgenlinkedin" and fallback is False


def test_primary_wins_then_lowest_id(user_db):
    _add_channel("zz", "ZZ")
    _add_prompt("b", ["platform:ZZ"])
    _add_prompt("a", ["platform:ZZ"])
    assert resolve_draft_template("ZZ")[0]["id"] == "a"
    _add_prompt("c", ["platform:ZZ", "draft:primary"])
    assert resolve_draft_template("ZZ")[0]["id"] == "c"


def test_falls_back_to_generic_template(user_db):
    _add_prompt("generic", ["platform:*"])
    row, fallback = resolve_draft_template("Nowhere")
    assert row["id"] == "generic" and fallback is True


def test_no_template_at_all(user_db):
    _delete_tag("platform:*")
    assert resolve_draft_template("Nowhere") == (None, False)


def test_fill_leaves_unknown_placeholders_and_literal_braces():
    out = fill_draft_template("{Title} {Content} {{json}}", {"Title": "Hi"})
    assert out == "Hi {Content} {json}"


def test_fill_survives_a_lone_brace():
    out = fill_draft_template('Example: {"a": 1 and {Title} } done', {"Title": "Hi"})
    assert out == 'Example: {"a": 1 and Hi } done'


@pytest.mark.parametrize("template, bad", [
    ("x {Title.__class__} y", ["{Title.__class__}"]),
    ("x {Title[0]} y", ["{Title[0]}"]),
    ("{{not.a.field}} {Title}", []),
    ("{Content} {Prefered_Length}", []),
])
def test_unsafe_field_detection(template, bad):
    assert unsafe_template_fields(template) == bad


def test_create_and_update_refuse_unsafe_templates(user_db):
    with pytest.raises(HTTPException) as err:
        config_manager.create_prompt(PromptConfig(id="x", name="x", template="{Title.__class__}"))
    assert err.value.status_code == 422
    with pytest.raises(HTTPException):
        config_manager.update_prompt("x", PromptConfigUpdate(template="{Goal[0]}"))


def test_generation_continues_past_an_idea_with_no_template(user_db, monkeypatch):
    """One idea with no template fails with the new message; the others still draft."""
    import generate_project_items as gpi
    from generate_items_models import GenerateItemsRequest

    _delete_tag("platform:*")

    async def fake_invoke(query):
        class R:
            output = f"<p>{query.prompt_id}</p>"
            timestamp = "t"
        return R()

    monkeypatch.setattr(gpi, "invoke", fake_invoke)
    monkeypatch.setattr(gpi, "persist_items", lambda *a, **k: None)
    monkeypatch.setattr(gpi, "get_items", lambda *a, **k: [])

    def idea(i, platform):
        return {"id": i, "title": "T", "description": "D", "content_type": "story",
                "platform": platform, "goal": "G"}

    request = GenerateItemsRequest(project_id="p", selected_ideas=[
        idea("one", "Nowhere"), idea("two", "Reddit")])
    result = asyncio.run(gpi.process_generate_project_items(request))
    items = result.data["items_dict"]
    assert items["one"]["generated_content"] is None
    assert "platform:Nowhere" in items["one"]["generation_error"]
    assert items["two"]["generated_content"]
