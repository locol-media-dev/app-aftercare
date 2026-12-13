"""The shared (cross-user) SQLite database: one path, one way to connect.

Per-user data lives in db/users/<user_id>.sqlite and is reached through
db_manager.get_db_connection(). Everything that is *not* one user's - the users table
today, and the plugin tables (holds, redemptions, outbox) - lives here.

Before this module the path was hardcoded in user_management.py and db_manager.py
separately, and every caller did a bare sqlite3.connect() with the 5s default busy
timeout. That was tolerable while only register/login wrote here. Once a background
delivery loop writes to the same file as request threads, a writer that finds the file
locked needs to wait rather than fail, so connect() sets an explicit timeout.

Journal mode is deliberately left at SQLite's default (rollback journal), not WAL. WAL
is sticky - it changes the on-disk files for every later reader, adds -wal/-shm side
files that a naive copy-the-.sqlite backup would miss, and misbehaves on network
filesystems some storage classes provide. Short transactions plus a busy timeout are
enough at a single replica's write rate.

SHARED_DB_PATH is read at call time, so tests (and scripts/create_user_database.py)
can point it elsewhere by assigning the module attribute.
"""

import os
import sqlite3
from contextlib import contextmanager
from typing import Iterator

# The connection and row types, for the shared-database modules (holds, assistant tokens,
# redemption, resend) to annotate with. They run their SQL through this module, as
# user_management, accounts and the outbox do; 04a §3's rule keeps sqlite3 itself to
# repositories, db_manager and here. Moving that SQL into repositories is open (04a §9).
Connection = sqlite3.Connection
Row = sqlite3.Row

SHARED_DB_PATH = "./db/persistent_data.sqlite"

# Seconds a connection waits on a lock held by another writer before raising
# "database is locked". Well under Web's 10s register timeout, well over any
# transaction this app holds open.
BUSY_TIMEOUT_SECONDS = 5


def connect() -> sqlite3.Connection:
    """Open a connection to the shared database. The caller closes it."""
    return sqlite3.connect(SHARED_DB_PATH, timeout=BUSY_TIMEOUT_SECONDS)


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    """Connection scoped to a block: commit on success, roll back on error, always close.

    sqlite3.Connection's own context manager commits or rolls back but does not close,
    which is how user_management.register_user() leaked a connection on its
    username-taken early return.
    """
    conn = connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """Add `column` to an existing shared table once. The schema's only migration step.

    CREATE TABLE IF NOT EXISTS leaves an older table as it was, so a column added
    later has to be added explicitly. `table`, `column` and `decl` are constants from
    this module, never input, so formatting them into the statement is safe (and SQLite
    cannot bind identifiers).
    """
    existing = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
    if column not in existing:
        conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {decl}')


def init_shared_schema() -> None:
    """Create every shared table that does not exist yet. Idempotent.

    Called from the FastAPI lifespan at startup, and lazily by the modules that own
    each table (user_management.init_users_table() still runs on register/login), so
    a process that never ran the lifespan - a script, a TestClient used without
    `with` - still finds its tables.
    """
    directory = os.path.dirname(SHARED_DB_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)

    with connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                email TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_login TEXT,
                is_active BOOLEAN DEFAULT 1
            )
        """)
        # Account holds (holds.py). Primary key (user_id, name): a user holds each
        # named condition at most once. The second index serves users_with_hold(),
        # which pages through one hold name in placement order.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS account_holds (
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                owner TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, name)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS account_holds_by_name
            ON account_holds (name, created_at, user_id)
        """)
        # Async plugin deliveries (plugins/outbox.py). One row per event per
        # subscribed plugin. `envelope` is Fernet-encrypted JSON: it holds emails and
        # may hold a redeem link. Times used for scheduling are unix seconds (REAL),
        # so comparisons do not depend on ISO string formats.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS plugin_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plugin TEXT NOT NULL,
                event TEXT NOT NULL,
                delivery_id TEXT NOT NULL UNIQUE,
                envelope TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS plugin_outbox_due
            ON plugin_outbox (status, next_attempt_at, id)
        """)
        # Redeemable hold links (plugins/redemption.py). Only the SHA-256 of each
        # token is stored; the token itself exists in the emailed URL alone.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS hold_redemptions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                hold TEXT NOT NULL,
                expires_at REAL NOT NULL,
                used_at TEXT
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS hold_redemptions_by_hold
            ON hold_redemptions (user_id, hold)
        """)
        # Added with CORE-14 (resend from the login screen). Rows minted before it
        # have NULLs: no recorded TTL (treated as the 48h default) and no issue time
        # (never counted against the resend limit).
        _add_column_if_missing(conn, "hold_redemptions", "ttl_hours", "INTEGER")
        _add_column_if_missing(conn, "hold_redemptions", "created_at", "REAL")
        _add_column_if_missing(conn, "hold_redemptions", "issued_by", "TEXT")
        # Short-lived proof that someone just entered the right password for a held
        # account, so it may ask for a fresh hold link (plugins/resend.py). Only the
        # SHA-256 of each token is stored.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS hold_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
        """)
        # Assistant access tokens for the MCP interface (assistant_tokens.py, CORE-34).
        # Shared, not per-user: the token is what *selects* the user, so it has to be
        # found before any user file can be opened. Only the SHA-256 is stored. Times
        # are unix seconds. source is 'manual' (created on the Connect page) or 'oauth'
        # (CORE-43); parent_id links an OAuth access token to its refresh token family.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS assistant_tokens (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                scopes TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'access',
                source TEXT NOT NULL DEFAULT 'manual',
                client_id TEXT,
                parent_id TEXT,
                created_at REAL NOT NULL,
                last_used_at REAL,
                expires_at REAL NOT NULL,
                revoked_at REAL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS assistant_tokens_by_user
            ON assistant_tokens (user_id, created_at)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS assistant_tokens_by_family
            ON assistant_tokens (parent_id)
        """)
        # OAuth sign-in for remote MCP clients (mcp_oauth.py, CORE-43). Clients are
        # either registered (kind 'dcr') or identified by a metadata document URL that
        # is fetched and cached (kind 'cimd'). Requests and codes are short-lived; codes
        # are stored only as SHA-256. Times are unix seconds.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_clients (
                client_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                redirect_uris TEXT NOT NULL,
                fetched_at REAL NOT NULL,
                owner_user_id TEXT
            )
        """)
        # CORE-45: a client registered through /oauth/register belongs to the first user
        # who approves it. Null for metadata-document clients, which every user shares.
        _add_column_if_missing(conn, "oauth_clients", "owner_user_id", "TEXT")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_requests (
                id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                client_name TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                code_challenge TEXT NOT NULL,
                scopes TEXT NOT NULL,
                state TEXT,
                expires_at REAL NOT NULL,
                used_at REAL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_codes (
                code_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                client_id TEXT NOT NULL,
                client_name TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                code_challenge TEXT NOT NULL,
                scopes TEXT NOT NULL,
                family_id TEXT NOT NULL,
                expires_at REAL NOT NULL,
                used_at REAL
            )
        """)
        create_app_scanner_tables(conn)


def create_app_scanner_tables(conn: sqlite3.Connection) -> None:
    """The two shared tables behind app scanners (CORE-57, CORE-58). Idempotent.

    Called from init_shared_schema() and lazily by plugins/app_scanner.py. Both hold ids
    and times only: no survey answers, paths or addresses (those stay in the user's own
    database).

    - app_scanner_schedules: which (user, app, scanner) has a schedule that isn't Off,
      so an app_scanner plugin can rebuild its timers without core opening every user's
      file. Written in the same request as the per-user setting.
    - scan_run_index: which user a scan run belongs to, so a plugin reporting on a run
      by its id never names (or chooses) the user. Deleted with the run.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS app_scanner_schedules (
            user_id TEXT NOT NULL,
            app_id TEXT NOT NULL,
            plugin TEXT NOT NULL,
            scanner TEXT NOT NULL,
            schedule TEXT NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (user_id, app_id, plugin, scanner)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS app_scanner_schedules_by_plugin
        ON app_scanner_schedules (plugin, user_id, app_id, scanner)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scan_run_index (
            run_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            plugin TEXT NOT NULL,
            created_at REAL NOT NULL
        )
    """)
