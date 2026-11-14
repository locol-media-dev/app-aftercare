import sqlite3
import os
from typing import Iterator, Optional
from contextlib import contextmanager
from contextvars import ContextVar

from sql_identifiers import quote_identifier
import shared_db

# Context variable for current user context (works with async/await)
_current_user_id: ContextVar[Optional[str]] = ContextVar('current_user_id', default=None)

# Per-user database directory. The shared database's path lives in shared_db.py.
USER_DB_DIR = "./db/users"

def get_user_db_path(user_id: str) -> str:
    """Get the database path for a specific user"""
    if not user_id:
        raise ValueError("User ID cannot be empty")

    # Sanitize user_id to prevent path traversal attacks
    # Remove any directory separators and parent directory references
    sanitized_user_id = user_id.replace('/', '').replace('\\', '').replace('..', '').replace('\0', '')

    # Validate that the user_id is a valid UUID or alphanumeric string
    if not sanitized_user_id or sanitized_user_id != user_id:
        raise ValueError(f"Invalid user ID format. User ID cannot contain path separators or special characters.")

    # Additional check: ensure user_id is alphanumeric with hyphens only (UUID format)
    import re
    if not re.match(r'^[a-zA-Z0-9_-]+$', user_id):
        raise ValueError(f"Invalid user ID format. Must contain only alphanumeric characters, hyphens, and underscores.")

    # Ensure user db directory exists
    os.makedirs(USER_DB_DIR, exist_ok=True)

    return f"{USER_DB_DIR}/{user_id}.sqlite"

# The user a block is *pinned* to (CORE-45). Set only by user_context(..., pinned=True),
# which the MCP tools use: an assistant token speaks for exactly one user, so nothing
# reached from a tool call may switch to another user's file - not by mistake, and not
# because a model asked it to. While a pin is set, every attempt to make anyone else the
# current user raises. REST requests never pin, so their behaviour is unchanged.
#
# ContextVars are copied into run_in_threadpool workers, so the pin follows a handler
# into the thread it runs in. A worker that set it couldn't leak it back out either way.
_pinned_user_id: ContextVar[Optional[str]] = ContextVar('pinned_user_id', default=None)


class UserContextViolation(RuntimeError):
    """Code inside a pinned block tried to act as a different user (CORE-45)."""


def _check_pin(user_id: Optional[str]) -> None:
    pinned = _pinned_user_id.get()
    if pinned is not None and user_id != pinned:
        raise UserContextViolation("the current user is pinned for this call")


def set_current_user(user_id: str):
    """Set the current user context for database operations"""
    _check_pin(user_id)
    _current_user_id.set(user_id)

def get_current_user() -> Optional[str]:
    """Get the current user ID from context"""
    return _current_user_id.get()

def get_pinned_user() -> Optional[str]:
    """The user the current block is pinned to, or None outside an MCP call."""
    return _pinned_user_id.get()

@contextmanager
def user_context(user_id: str, pinned: bool = False) -> Iterator[None]:
    """Run a block as `user_id` and put the previous value back afterwards.

    For the MCP tools (mcp_server/context.py), which set the user per tool call rather
    than per HTTP request: reset() rather than set(None), so a nested or interleaved
    call can't leave the wrong user behind.

    pinned=True also fixes the user for the block (CORE-45): set_current_user(),
    a nested user_context() and get_current_user_db_path() all refuse any other user
    until the block ends. Inside an existing pin only the same user is accepted.
    """
    if not user_id:
        raise ValueError("User ID cannot be empty")
    _check_pin(user_id)
    token = _current_user_id.set(user_id)
    pin_token = _pinned_user_id.set(user_id) if pinned else None
    try:
        yield
    finally:
        if pin_token is not None:
            _pinned_user_id.reset(pin_token)
        _current_user_id.reset(token)

def get_current_user_db_path() -> str:
    """Get the current user's database path"""
    user_id = get_current_user()
    if not user_id:
        raise ValueError("No current user set. Call set_current_user() first.")
    # Belt and braces: even if something wrote the ContextVar directly, a pinned call
    # never opens another user's file.
    _check_pin(user_id)
    return get_user_db_path(user_id)

def get_db_connection(user_specific: bool = True) -> sqlite3.Connection:
    """
    Get a database connection
    
    Args:
        user_specific: If True, connect to current user's db. If False, connect to main db.
    """
    if not user_specific:
        return shared_db.connect()

    return sqlite3.connect(get_current_user_db_path())

def init_user_database(user_id: str):
    """Initialize a new user database with all required tables and data"""
    user_db_path = get_user_db_path(user_id)

    # Set current user context
    set_current_user(user_id)

    # Create the database file
    conn = sqlite3.connect(user_db_path)
    cursor = conn.cursor()

    # Import config manager for paths

    # Create channels table and related tags table
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='channels'")
    if not cursor.fetchone():
        cursor.execute("""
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
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS channel_tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id TEXT NOT NULL,
                tag TEXT NOT NULL,
                FOREIGN KEY (channel_id) REFERENCES channels(id)
            )
        """)
        conn.commit()
        # Load channels data
        from load_channels import sync_channel_table
        sync_channel_table("")

    # Per-user settings, such as which LLM the pipeline uses (llm_selection.py)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    conn.commit()

    # Create llms table
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='llms'")
    if not cursor.fetchone():
        cursor.execute("""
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
        conn.commit()
        # Load llms data
        from load_llms import sync_table
        sync_table("", "llms")

    # Create prompts table and related tags table
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='prompts'")
    if not cursor.fetchone():
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS prompts (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                template TEXT NOT NULL,
                parent TEXT,
                create_datetime TEXT,
                replace_datetime TEXT
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS prompt_tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prompt_id TEXT NOT NULL,
                tag TEXT NOT NULL,
                FOREIGN KEY (prompt_id) REFERENCES prompts(id)
            )
        """)
        conn.commit()
        # Load prompts data
        from load_prompts import sync_prompts_table
        sync_prompts_table("")

    conn.close()

    print(f"Initialized database with tables for user: {user_id}")


def ensure_user_defaults_seeded(user_id: str):
    """
    Idempotently repair a user's channels/llms/prompts tables if missing or empty.

    init_user_database() only seeds a table the first time it's created, so a user
    whose seed step failed partway (e.g. a transient config-directory issue) can be
    left with a table that exists but has zero rows, with nothing to ever retry it.
    This re-checks row counts and re-syncs any empty table.
    """
    # Create any tables that don't exist yet (no-op for tables that already exist)
    init_user_database(user_id)

    user_db_path = get_user_db_path(user_id)
    conn = sqlite3.connect(user_db_path)
    cursor = conn.cursor()

    def _is_empty(table_name: str) -> bool:
        cursor.execute(f"SELECT COUNT(*) FROM {quote_identifier(table_name)}")
        return cursor.fetchone()[0] == 0


    if _is_empty("channels"):
        from load_channels import sync_channel_table
        sync_channel_table("")

    if _is_empty("llms"):
        from load_llms import sync_table
        sync_table("", "llms")

    if _is_empty("prompts"):
        from load_prompts import sync_prompts_table
        sync_prompts_table("")

    conn.close()

    # Give the default LLM its Bifrost virtual key if it hasn't got one - including
    # for users who registered before Bifrost was configured, or whose row was reset
    # by a config resync. No-op once the row holds a key, and it never raises.
    from bifrost_manager import provision_default_llm
    provision_default_llm(user_id)


def clear_current_user():
    """Clear the current user context"""
    _check_pin(None)
    _current_user_id.set(None)