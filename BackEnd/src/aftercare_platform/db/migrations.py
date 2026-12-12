"""The per-user schema and the chain of migrations that builds it (step 2, NFR-ARCH-03).

Every per-user table is created here and nowhere else. Before step 2 each module created
its own tables on first use, which had three costs: the same table was defined in up to
five places that could drift (L-08), a brand-new account's first *read* wrote to its
database, and nothing recorded which shape a file was in.

The chain starts at the schema the rebuild started from (migration 1). There is no
built-in upgrade from databases made by the original app: v2 is installed fresh and old
data, if any, comes across with a separate import tool (NFR-DATA-01, 04a §8). Migration 1
uses CREATE TABLE IF NOT EXISTS so a database the rebuild itself made before this
module existed is adopted as it is.

The version lives in user_settings under `schema_version` (04a §8). To change the
schema, append a function to MIGRATIONS: never edit one that has shipped.
"""
import sqlite3
from typing import Callable, List

SCHEMA_VERSION_KEY = "schema_version"


def _v1_initial_schema(cur: sqlite3.Cursor) -> None:
    """Everything a user's file held when the rebuild started (pre-refactor-2026-12-12)."""
    # Settings: pipeline_llm_id (llm_selection.py), start_page (user_preferences.py),
    # and this module's schema_version.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    # D6 channels and drafting templates, seeded from BackEnd/config by db_manager.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS channels (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT,
            content_types TEXT,
            guidance TEXT,
            max_length INTEGER,
            enabled INTEGER DEFAULT 1,
            create_datetime TEXT,
            replace_datetime TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS channel_tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id TEXT NOT NULL,
            tag TEXT NOT NULL,
            FOREIGN KEY (channel_id) REFERENCES channels(id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS prompts (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            template TEXT NOT NULL,
            parent TEXT,
            create_datetime TEXT,
            replace_datetime TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS prompt_tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            prompt_id TEXT NOT NULL,
            tag TEXT NOT NULL,
            FOREIGN KEY (prompt_id) REFERENCES prompts(id)
        )
    """)

    # D7 LLM rows (APIkey is Fernet-encrypted, db_crypto.py).
    cur.execute("""
        CREATE TABLE IF NOT EXISTS llms (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            APIstyle TEXT NOT NULL,
            APIkey TEXT,
            APIurl TEXT,
            model TEXT,
            parent TEXT,
            create_datetime TEXT,
            replace_datetime TEXT
        )
    """)

    # D1 story discovery.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS business_survey_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            survey_id TEXT UNIQUE NOT NULL,
            data TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS story_ideas (
            id TEXT PRIMARY KEY,
            idea_data TEXT NOT NULL,
            create_datetime TEXT NOT NULL
        )
    """)

    # D2 campaigns. projects and items share the drop-down shape persist_data.py reads.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            parent TEXT,
            create_datetime TEXT,
            replace_datetime TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS items (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            parent TEXT,
            create_datetime TEXT,
            replace_datetime TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS project_data (
            id TEXT PRIMARY KEY,
            survey_type TEXT,
            survey_data TEXT,
            question_set TEXT,
            create_datetime TEXT,
            update_datetime TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS project_brainstorm_ideas (
            project_id TEXT NOT NULL,
            id TEXT NOT NULL,
            idea_data TEXT NOT NULL,
            create_datetime TEXT NOT NULL,
            PRIMARY KEY (project_id, id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS item_stars (
            project_id TEXT NOT NULL,
            item_id    TEXT NOT NULL,
            starred_at TEXT NOT NULL,
            PRIMARY KEY (project_id, item_id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS brainstorm_content_snippets (
            id TEXT PRIMARY KEY,
            idea_id TEXT NOT NULL,
            prompt TEXT NOT NULL,
            response TEXT NOT NULL,
            create_datetime TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # D3 drafting: every generated draft and every editor re-prompt.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS query_history (
            id TEXT PRIMARY KEY,
            project_id TEXT,
            item_id TEXT,
            channel_id TEXT,
            prompt_id TEXT,
            content TEXT,
            fields TEXT,
            llm TEXT,
            prompt_template TEXT,
            query TEXT,
            response TEXT,
            panel_fractions TEXT,
            rag_on_off BOOLEAN,
            raw_output TEXT,
            query_datetime TEXT
        )
    """)

    # D5 voice.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS voices (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            voice_prompt TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS project_voices (
            project_id TEXT PRIMARY KEY,
            voice_id TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # D4 app health: My Apps and the app-scanner runs (scans.py).
    cur.execute("""
        CREATE TABLE IF NOT EXISTS apps (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            survey_json TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS app_scanner_settings (
            app_id TEXT NOT NULL,
            scanner TEXT NOT NULL,
            enabled INTEGER NOT NULL,
            options_json TEXT NOT NULL,
            run_now INTEGER NOT NULL,
            schedule_json TEXT NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (app_id, scanner)
        )
    """)
    # step/progress/step_at/news_at: CORE-62. options_json: CORE-71.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS scan_runs (
            id TEXT PRIMARY KEY,
            app_id TEXT NOT NULL,
            scanner TEXT NOT NULL,
            trigger TEXT NOT NULL,
            status TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            summary_json TEXT,
            truncated INTEGER NOT NULL DEFAULT 0,
            scanner_version TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            started_at REAL,
            finished_at REAL,
            step TEXT NOT NULL DEFAULT '',
            progress INTEGER,
            step_at REAL,
            news_at REAL,
            options_json TEXT
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS scan_runs_by_app
        ON scan_runs (app_id, scanner, created_at)
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS scan_findings (
            run_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            fingerprint TEXT NOT NULL,
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            location TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            fix TEXT NOT NULL,
            reference_url TEXT,
            PRIMARY KEY (run_id, seq),
            UNIQUE (run_id, fingerprint)
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS scan_findings_by_fingerprint
        ON scan_findings (fingerprint)
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS scan_run_steps (
            run_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            label TEXT NOT NULL,
            started_at REAL NOT NULL,
            PRIMARY KEY (run_id, seq)
        )
    """)
    # Separate from scan_runs so the results page doesn't read 64 KB per run.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS scan_run_output (
            run_id TEXT PRIMARY KEY,
            text TEXT NOT NULL,
            cut INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL
        )
    """)
    # CORE-63: the plain-words reading of a finished run.
    cur.execute("""
        CREATE TABLE IF NOT EXISTS scan_run_explanations (
            run_id TEXT PRIMARY KEY,
            text TEXT NOT NULL,
            llm_label TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        )
    """)


def _v2_draft_versions(cur: sqlite3.Cursor) -> None:
    """Step 3, D3 drafting: one append-only table of draft versions replaces
    query_history (04a §2.3). The newest row for an idea is its current draft; origin
    is recorded, not guessed (L-07); the prompt context the editor used to copy into
    every row (content, fields, panel_fractions) is not kept. query_history's rows are
    not carried over (NFR-DATA-01): the rebuild has no production data."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS draft_versions (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            idea_id TEXT NOT NULL,
            channel_id TEXT NOT NULL DEFAULT '',
            origin TEXT NOT NULL CHECK (origin IN ('generated', 'revised', 'manual',
                'assistant_generated', 'assistant_revised', 'assistant_saved')),
            html TEXT NOT NULL,
            delta_json TEXT NOT NULL DEFAULT '[]',
            template_id TEXT,
            llm_id TEXT,
            voice_id TEXT,
            instruction TEXT,
            context_hash TEXT,
            created_at TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS draft_versions_by_idea
        ON draft_versions (project_id, idea_id, created_at)
    """)
    cur.execute("DROP TABLE IF EXISTS query_history")


def _v3_campaigns(cur: sqlite3.Cursor) -> None:
    """Step 4, D2 campaigns (04a §2.2). A project's post ideas become one row each in
    post_ideas, ordered by position, instead of JSON blobs rewritten by a replace-all
    save; idea_list_versions carries the list's version for If-Match. Stars and
    snippets get project-scoped tables of their own. items (the Content Editor's copy
    of the idea list, L-01) is dropped: the editor lists post_ideas. Rows of the tables
    replaced here are not carried over (NFR-DATA-01).

    An idea stores its channel's id, not its name, so renaming a channel keeps its
    ideas (Q7). projects gains archived_at."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS post_ideas (
            id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            content_type TEXT NOT NULL DEFAULT '',
            channel_id TEXT NOT NULL DEFAULT '',
            goal TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'post' CHECK (role IN ('introduction', 'post')),
            origin TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('generated', 'manual')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (project_id, id)
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS post_ideas_by_position ON post_ideas (project_id, position)
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS idea_list_versions (
            project_id TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS idea_stars (
            project_id TEXT NOT NULL,
            idea_id TEXT NOT NULL,
            starred_at TEXT NOT NULL,
            PRIMARY KEY (project_id, idea_id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS idea_snippets (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            idea_id TEXT NOT NULL,
            prompt TEXT NOT NULL,
            response TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idea_snippets_by_idea ON idea_snippets (project_id, idea_id, created_at)
    """)
    columns = {row[1] for row in cur.execute("PRAGMA table_info(projects)").fetchall()}
    if "archived_at" not in columns:
        cur.execute("ALTER TABLE projects ADD COLUMN archived_at TEXT")
    for table in ("project_brainstorm_ideas", "item_stars", "brainstorm_content_snippets", "items"):
        cur.execute(f"DROP TABLE IF EXISTS {table}")


def _v4_story_discovery(cur: sqlite3.Cursor) -> None:
    """Step 5, D1 story discovery (04a §2.1). The business survey becomes one profile row
    of canonical answers ({question_id: value}) with a version for If-Match, in place of
    business_survey_data, whose save deleted and re-inserted the whole survey and kept
    no version. Story ideas become one row each in `stories`, split into columns, with
    the set they were generated in; they were JSON blobs in story_ideas. (The new table
    can't reuse the name story_ideas: every table is created once, NFR-ARCH-03.) Rows of
    the tables replaced here are not carried over (NFR-DATA-01)."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS business_profile (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            answers_json TEXT NOT NULL DEFAULT '{}',
            version INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS stories (
            id TEXT PRIMARY KEY,
            set_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            title TEXT NOT NULL,
            angle TEXT NOT NULL DEFAULT '',
            why_relevant TEXT NOT NULL DEFAULT '',
            topics_json TEXT NOT NULL DEFAULT '[]',
            emotion TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)
    for table in ("business_survey_data", "story_ideas"):
        cur.execute(f"DROP TABLE IF EXISTS {table}")


def _v5_project_voice(cur: sqlite3.Cursor) -> None:
    """Step 6, D5 voice and D2 (04a §2.4). Which voice a project writes in becomes
    projects.voice_id, owned by D2, in place of the project_voices table. A voice_id
    whose voice was deleted reads as no voice (D2 resolves it through D5), so deleting a
    voice writes nothing in D2's tables. Rows of project_voices are not carried over
    (NFR-DATA-01)."""
    columns = {row[1] for row in cur.execute("PRAGMA table_info(projects)").fetchall()}
    if "voice_id" not in columns:
        cur.execute("ALTER TABLE projects ADD COLUMN voice_id TEXT")
    cur.execute("DROP TABLE IF EXISTS project_voices")


# Index n holds the migration that takes a file from version n to n + 1.
MIGRATIONS: List[Callable[[sqlite3.Cursor], None]] = [
    _v1_initial_schema,
    _v2_draft_versions,
    _v3_campaigns,
    _v4_story_discovery,
    _v5_project_voice,
]

LATEST_VERSION = len(MIGRATIONS)


def schema_version(conn: sqlite3.Connection) -> int:
    """The version a user's file is at: 0 for a new (or pre-step-2) file."""
    try:
        row = conn.execute(
            "SELECT value FROM user_settings WHERE key = ?", (SCHEMA_VERSION_KEY,)
        ).fetchone()
    except sqlite3.OperationalError:   # no user_settings table yet
        return 0
    try:
        return int(row[0]) if row else 0
    except (TypeError, ValueError):
        return 0


def migrate(conn: sqlite3.Connection) -> int:
    """Bring a user's file up to LATEST_VERSION. Cheap when it's already there (one
    SELECT), so it runs on every authenticated request through ensure_user_defaults_seeded.

    Each migration runs in its own BEGIN IMMEDIATE transaction and the version is
    re-read inside it, so two requests for one new account can't both apply a step.
    Returns the version the file ends at.
    """
    if schema_version(conn) >= LATEST_VERSION:
        return schema_version(conn)
    if conn.in_transaction:
        conn.commit()
    previous_isolation = conn.isolation_level
    conn.isolation_level = None   # explicit transactions below
    try:
        while True:
            conn.execute("BEGIN IMMEDIATE")
            try:
                version = schema_version(conn)
                if version >= LATEST_VERSION:
                    conn.execute("COMMIT")
                    return version
                cur = conn.cursor()
                MIGRATIONS[version](cur)
                cur.execute(
                    "INSERT INTO user_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (SCHEMA_VERSION_KEY, str(version + 1)),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.isolation_level = previous_isolation
