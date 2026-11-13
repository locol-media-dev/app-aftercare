"""CORE-26: channel definitions carry content types, guidance, limits and tags."""

import pytest
from fastapi import HTTPException

import config_manager
import load_channels
from channels import find_channel, list_channels, list_enabled
from models import ChannelConfig, ChannelConfigUpdate


def test_new_user_channels_have_the_new_columns(user_db):
    channel = find_channel("reddit")
    assert channel is not None
    assert set(channel) >= {"description", "content_types", "guidance", "max_length",
                            "enabled", "tags"}
    assert channel["enabled"] is True


def test_seed_yaml_fields_are_loaded(user_db, tmp_path):
    (tmp_path / "c.yaml").write_text(
        'id: "demo"\n'
        'name: Demo\n'
        'tags: [Demo, Social]\n'
        'description: "A demo channel"\n'
        'content_types: [story, question]\n'
        'max_length: 500\n'
        'enabled: false\n'
        'guidance: |\n'
        '  Keep it short.\n'
        'surprise: true\n',
        encoding="utf-8",
    )
    load_channels.sync_channel_table("", str(tmp_path))
    demo = find_channel("demo")
    assert demo["description"] == "A demo channel"
    assert demo["content_types"] == ["story", "question"]
    assert demo["guidance"].strip() == "Keep it short."
    assert demo["max_length"] == 500
    assert demo["enabled"] is False
    assert demo["tags"] == ["Demo", "Social"]
    assert "demo" not in {c["id"] for c in list_enabled()}


def test_crud_round_trip_including_tags(user_db):
    config_manager.create_channel(ChannelConfig(
        id="li", name="LinkedIn", content_types=["post"], guidance="g", max_length=3000,
        tags=["LinkedIn", "Social"]))
    config_manager.update_channel("li", ChannelConfigUpdate(
        guidance="better", tags=["LinkedIn"], enabled=False))
    li = find_channel("li")
    assert li["guidance"] == "better"
    assert li["tags"] == ["LinkedIn"]
    assert li["content_types"] == ["post"]          # untouched by the update
    assert li["enabled"] is False


def test_max_length_zero_clears_the_limit(user_db):
    config_manager.create_channel(ChannelConfig(id="x1", name="X1", max_length=280))
    config_manager.update_channel("x1", ChannelConfigUpdate(max_length=0))
    assert find_channel("x1")["max_length"] is None


def test_names_are_unique_case_insensitively(user_db):
    with pytest.raises(HTTPException) as err:
        config_manager.create_channel(ChannelConfig(id="other", name="REDDIT"))
    assert err.value.status_code == 409
    # Renaming a channel to its own name is fine.
    config_manager.update_channel("reddit", ChannelConfigUpdate(name="Reddit"))


@pytest.mark.parametrize("fields", [
    {"max_length": 100001},
    {"guidance": "g" * 4001},
    {"name": "   "},
])
def test_validation(user_db, fields):
    with pytest.raises(HTTPException) as err:
        config_manager.update_channel("reddit", ChannelConfigUpdate(**fields))
    assert err.value.status_code == 422


def test_list_is_ordered_by_name(user_db):
    config_manager.create_channel(ChannelConfig(id="a1", name="aardvark"))
    names = [c["name"] for c in list_channels()]
    assert names == sorted(names, key=str.lower)
