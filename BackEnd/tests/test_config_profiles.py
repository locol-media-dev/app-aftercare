"""CORE-24 (edition config profiles) and CORE-25 (example LLMs for self-hosted installs)."""

from pathlib import Path

import pytest

import config_manager
from config_manager import get_config_profile, get_seed_dirs, load_seed_records

REAL_CONFIG = Path(__file__).resolve().parents[1] / "config"


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    """A throwaway LOCOL_CONFIG_LOCATION with a one-record default seed per kind."""
    root = tmp_path / "config"
    for kind in config_manager.SEED_KINDS:
        (root / "default" / kind).mkdir(parents=True)
    (root / "default" / "llms" / "llm.yaml").write_text(
        'id: "default"\nname: "Locol AI Default"\nAPIstyle: "openai"\n', encoding="utf-8")
    (root / "default" / "channels" / "c.yaml").write_text(
        'id: "reddit"\nname: Reddit\ntags: [Reddit]\n', encoding="utf-8")
    monkeypatch.setenv("LOCOL_CONFIG_LOCATION", str(root))
    monkeypatch.delenv("LOCOL_CONFIG_PROFILE", raising=False)
    return root


def test_unset_profile_is_default_only(config_dir):
    assert get_config_profile() is None
    assert [r["id"] for r in load_seed_records("llms")] == ["default"]
    assert len(get_seed_dirs("llms")) == 1


def test_profile_adds_records_and_wins_on_id(config_dir, monkeypatch):
    (config_dir / "personal" / "channels").mkdir(parents=True)
    (config_dir / "personal" / "channels" / "c.yaml").write_text(
        'id: "reddit"\nname: Reddit (personal)\n---\nid: "blog"\nname: Blog\n',
        encoding="utf-8")
    monkeypatch.setenv("LOCOL_CONFIG_PROFILE", "personal")
    records = load_seed_records("channels")
    assert [r["id"] for r in records] == ["reddit", "blog"]
    assert records[0]["name"] == "Reddit (personal)"


def test_missing_profile_kind_uses_default_alone(config_dir, monkeypatch):
    monkeypatch.setenv("LOCOL_CONFIG_PROFILE", "personal")      # no config/personal at all
    assert [r["id"] for r in load_seed_records("llms")] == ["default"]


@pytest.mark.parametrize("bad", ["../x", "a/b", "Personal", "default", "x" * 33, "a b"])
def test_invalid_profile_names_are_ignored(config_dir, monkeypatch, capsys, bad):
    monkeypatch.setenv("LOCOL_CONFIG_PROFILE", bad)
    assert get_config_profile() is None
    assert len(get_seed_dirs("channels")) == 1
    assert "not a valid profile name" in capsys.readouterr().out


def test_overriding_the_default_llm_warns(config_dir, monkeypatch, capsys):
    (config_dir / "personal" / "llms").mkdir(parents=True)
    (config_dir / "personal" / "llms" / "x.yaml").write_text(
        'id: "default"\nname: "Mine"\nAPIstyle: "openai"\n', encoding="utf-8")
    monkeypatch.setenv("LOCOL_CONFIG_PROFILE", "personal")
    load_seed_records("llms")
    assert "Bifrost marker row" in capsys.readouterr().out


def test_new_user_is_seeded_from_the_merged_profile(config_dir, monkeypatch, registered_user):
    (config_dir / "personal" / "llms").mkdir(parents=True)
    (config_dir / "personal" / "llms" / "x.yaml").write_text(
        'id: "extra"\nname: "Extra (example)"\nAPIstyle: "claude"\nAPIkey: ""\n',
        encoding="utf-8")
    monkeypatch.setenv("LOCOL_CONFIG_PROFILE", "personal")
    import db_manager
    db_manager.set_current_user(registered_user())
    try:
        ids = {row["id"] for row in config_manager.get_all_llms()}
    finally:
        db_manager.clear_current_user()
    assert ids == {"default", "extra"}


def test_empty_seed_never_wipes_a_table(user_db, tmp_path):
    """The syncs delete rows missing from the seed; an empty directory must not apply."""
    import load_channels
    from channels import list_channels
    before = len(list_channels())
    load_channels.sync_channel_table("", str(tmp_path / "nothing-here"))
    assert len(list_channels()) == before
