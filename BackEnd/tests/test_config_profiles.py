"""CORE-24 (edition config profiles) and CORE-25 (example LLMs for self-hosted installs)."""

from pathlib import Path

import pytest

import config_manager
from config_manager import get_config_profile, get_seed_dirs, load_seed_records

REAL_CONFIG = Path(__file__).resolve().parents[1] / "config"


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    """A throwaway AFTERCARE_CONFIG_LOCATION with a one-record default seed per kind."""
    root = tmp_path / "config"
    for kind in config_manager.SEED_KINDS:
        (root / "default" / kind).mkdir(parents=True)
    (root / "default" / "llms" / "llm.yaml").write_text(
        'id: "default"\nname: "App Aftercare Default"\nAPIstyle: "openai"\n', encoding="utf-8")
    (root / "default" / "channels" / "c.yaml").write_text(
        'id: "reddit"\nname: Reddit\ntags: [Reddit]\n', encoding="utf-8")
    monkeypatch.setenv("AFTERCARE_CONFIG_LOCATION", str(root))
    monkeypatch.delenv("AFTERCARE_CONFIG_PROFILE", raising=False)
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
    monkeypatch.setenv("AFTERCARE_CONFIG_PROFILE", "personal")
    records = load_seed_records("channels")
    assert [r["id"] for r in records] == ["reddit", "blog"]
    assert records[0]["name"] == "Reddit (personal)"


def test_missing_profile_kind_uses_default_alone(config_dir, monkeypatch):
    monkeypatch.setenv("AFTERCARE_CONFIG_PROFILE", "personal")      # no config/personal at all
    assert [r["id"] for r in load_seed_records("llms")] == ["default"]


@pytest.mark.parametrize("bad", ["../x", "a/b", "Personal", "default", "x" * 33, "a b"])
def test_invalid_profile_names_are_ignored(config_dir, monkeypatch, capsys, bad):
    monkeypatch.setenv("AFTERCARE_CONFIG_PROFILE", bad)
    assert get_config_profile() is None
    assert len(get_seed_dirs("channels")) == 1
    assert "not a valid profile name" in capsys.readouterr().out


def test_overriding_the_default_llm_warns(config_dir, monkeypatch, capsys):
    (config_dir / "personal" / "llms").mkdir(parents=True)
    (config_dir / "personal" / "llms" / "x.yaml").write_text(
        'id: "default"\nname: "Mine"\nAPIstyle: "openai"\n', encoding="utf-8")
    monkeypatch.setenv("AFTERCARE_CONFIG_PROFILE", "personal")
    load_seed_records("llms")
    assert "Bifrost marker row" in capsys.readouterr().out


def test_new_user_is_seeded_from_the_merged_profile(config_dir, monkeypatch, registered_user):
    (config_dir / "personal" / "llms").mkdir(parents=True)
    (config_dir / "personal" / "llms" / "x.yaml").write_text(
        'id: "extra"\nname: "Extra (example)"\nAPIstyle: "claude"\nAPIkey: ""\n',
        encoding="utf-8")
    monkeypatch.setenv("AFTERCARE_CONFIG_PROFILE", "personal")
    import db_manager
    db_manager.set_current_user(registered_user())
    try:
        from domains.llm import public as llms
        ids = {row["id"] for row in llms.list_llms()}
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


# ---- CORE-25: the shipped personal profile --------------------------------------


@pytest.fixture
def personal_profile(monkeypatch):
    """The real BackEnd/config with the personal profile on, as Compose runs it."""
    monkeypatch.setenv("AFTERCARE_CONFIG_LOCATION", str(REAL_CONFIG))
    monkeypatch.setenv("AFTERCARE_CONFIG_PROFILE", "personal")


EXAMPLE_IDS = {"openai-example", "claude-example", "gemini-example",
               "ollama-example", "lmstudio-example"}


def test_personal_profile_adds_five_example_rows(personal_profile):
    records = {r["id"]: r for r in load_seed_records("llms")}
    assert set(records) == {"default"} | EXAMPLE_IDS
    assert records["default"]["name"] == "App Aftercare Default"       # unchanged
    for llm_id in EXAMPLE_IDS:
        assert records[llm_id]["name"].endswith("(example)")
        assert records[llm_id]["APIkey"] == ""
        assert records[llm_id]["APIstyle"] in ("openai", "claude", "gemini")


def test_cloud_seed_is_only_the_default_row(monkeypatch):
    monkeypatch.setenv("AFTERCARE_CONFIG_LOCATION", str(REAL_CONFIG))
    monkeypatch.delenv("AFTERCARE_CONFIG_PROFILE", raising=False)
    assert [r["id"] for r in load_seed_records("llms")] == ["default"]


def test_new_personal_user_gets_six_rows_with_empty_keys(personal_profile, user_db):
    """encrypt_value passes an empty key through unchanged (db_crypto.py), so the example
    rows hold no key material at all until the user pastes one."""
    import sqlite3
    import db_manager
    from llm_selection import get_selection, set_selection
    conn = sqlite3.connect(db_manager.get_current_user_db_path())
    rows = dict(conn.execute("SELECT id, APIkey FROM llms").fetchall())
    conn.close()
    assert set(rows) == {"default"} | EXAMPLE_IDS
    for llm_id in EXAMPLE_IDS:
        assert not rows[llm_id]
    assert get_selection()["llm_id"] == "default"
    assert set_selection("claude-example")["has_key"] is False


def test_ollama_example_builds_an_openai_model_with_its_base_url(personal_profile, user_db):
    """No network: building the model doesn't call it."""
    from pydantic_ai.models.openai import OpenAIChatModel

    from llm import LLM
    llm = LLM("ollama-example")
    model = llm.llm_agent.model
    assert isinstance(model, OpenAIChatModel)
    assert model.model_name == "llama3.1:8b"
    assert str(model.client.base_url).rstrip("/") == "http://host.docker.internal:11434/v1"
