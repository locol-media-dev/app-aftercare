"""Step 2: every per-user table is created once, in its migration (NFR-ARCH-03, L-08).

Before step 2 each module created its own tables on first use, so one table could be
defined in five places and a new account's first read wrote to its database. These tests
hold the new rule in place.
"""
import re
import sqlite3
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
_CREATE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`]?(\w+)[\"`]?\s*\(", re.I)

# The only files allowed to create tables: the per-user migrations and the shared DB.
# Created by an early migration and dropped by a later one.
DROPPED_TABLES = {"query_history",   # migration 2, step 3: replaced by draft_versions
                  # migration 3, step 4: replaced by post_ideas, idea_stars, idea_snippets
                  "project_brainstorm_ideas", "item_stars", "brainstorm_content_snippets", "items",
                  # migration 4, step 5: replaced by business_profile and stories
                  "business_survey_data", "story_ideas",
                  # migration 5, step 6: replaced by projects.voice_id
                  "project_voices"}

SCHEMA_FILES = {
    "aftercare_platform/db/migrations.py",
    "shared_db.py",
}


def _creates():
    found = {}
    for path in SRC.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(SRC).as_posix()
        for name in _CREATE.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, []).append(rel)
    return found


def test_each_table_is_created_exactly_once():
    repeated = {name: files for name, files in _creates().items() if len(files) > 1}
    assert not repeated, f"tables created in more than one place: {repeated}"


def test_only_the_schema_files_create_tables():
    elsewhere = {name: files for name, files in _creates().items()
                 if any(f not in SCHEMA_FILES for f in files)}
    assert not elsewhere, f"CREATE TABLE outside the migrations: {elsewhere}"


def _tables(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def test_migrate_builds_every_table_and_records_the_version(tmp_path):
    from aftercare_platform.db import migrations

    conn = sqlite3.connect(tmp_path / "u.sqlite")
    assert migrations.schema_version(conn) == 0
    assert migrations.migrate(conn) == migrations.LATEST_VERSION
    assert migrations.schema_version(conn) == migrations.LATEST_VERSION

    per_user = {n for n, files in _creates().items()
                if files == ["aftercare_platform/db/migrations.py"]} - DROPPED_TABLES
    assert per_user and per_user <= _tables(conn)


def test_migrate_is_a_no_op_when_up_to_date(tmp_path):
    from aftercare_platform.db import migrations

    conn = sqlite3.connect(tmp_path / "u.sqlite")
    migrations.migrate(conn)
    before = conn.total_changes
    assert migrations.migrate(conn) == migrations.LATEST_VERSION
    assert conn.total_changes == before


def test_migrate_adopts_a_file_that_already_has_the_tables(tmp_path):
    """A rebuild-made file from before step 2 has the tables but no schema_version."""
    from aftercare_platform.db import migrations

    path = tmp_path / "u.sqlite"
    conn = sqlite3.connect(path)
    migrations.migrate(conn)
    conn.execute("DELETE FROM user_settings WHERE key = ?", (migrations.SCHEMA_VERSION_KEY,))
    conn.execute("INSERT INTO voices (id, name, voice_prompt) VALUES ('v', 'n', 'p')")
    conn.commit()

    assert migrations.migrate(conn) == migrations.LATEST_VERSION
    assert conn.execute("SELECT COUNT(*) FROM voices").fetchone()[0] == 1


def test_a_failed_migration_rolls_back_and_keeps_the_version(tmp_path, monkeypatch):
    from aftercare_platform.db import migrations

    conn = sqlite3.connect(tmp_path / "u.sqlite")
    migrations.migrate(conn)

    def broken(cur):
        cur.execute("CREATE TABLE half_done (x)")
        raise RuntimeError("boom")

    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS + [broken])
    monkeypatch.setattr(migrations, "LATEST_VERSION", len(migrations.MIGRATIONS))
    with pytest.raises(RuntimeError):
        migrations.migrate(conn)
    assert migrations.schema_version(conn) == len(migrations.MIGRATIONS) - 1
    assert "half_done" not in _tables(conn)


def test_a_new_account_has_every_table_before_its_first_request(registered_user):
    """So no read has to create one (A-005: GET never writes)."""
    import db_manager
    from aftercare_platform.db import migrations

    user_id = registered_user()
    conn = sqlite3.connect(db_manager.get_user_db_path(user_id))
    assert {"voices", "idea_stars", "post_ideas", "apps", "scan_runs", "draft_versions"} <= _tables(conn)
    assert "query_history" not in _tables(conn)   # dropped by migration 2 (step 3)
    assert migrations.schema_version(conn) == migrations.LATEST_VERSION
    # Seeded defaults are still copied in.
    for table in ("channels", "llms", "prompts"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] > 0


def test_reads_on_a_new_account_change_nothing(registered_user):
    import db_manager
    from domains.campaigns import public as campaigns
    from domains.voice import public as voice

    user_id = registered_user()
    path = db_manager.get_user_db_path(user_id)

    def fingerprint():
        conn = sqlite3.connect(path)
        try:
            return sorted(conn.execute("SELECT type, name, sql FROM sqlite_master").fetchall())
        finally:
            conn.close()

    before = fingerprint()
    with db_manager.user_context(user_id):
        voice.list_voices()
        campaigns.working_list()
        campaigns.list_projects()
        voice.get_or_none("no-such-voice")
    assert fingerprint() == before


def test_tenancy_is_re_exported_by_db_manager():
    """Old imports (from db_manager import user_context, ...) still reach the one ContextVar."""
    import db_manager
    from aftercare_platform import tenancy

    assert db_manager._current_user_id is tenancy._current_user_id
    assert db_manager._pinned_user_id is tenancy._pinned_user_id
    assert db_manager.user_context is tenancy.user_context
    assert db_manager.UserContextViolation is tenancy.UserContextViolation
