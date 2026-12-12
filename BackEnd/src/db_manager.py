import sqlite3
import os

from sql_identifiers import quote_identifier
import shared_db
from aftercare_platform.db.migrations import migrate
# Tenancy moved to aftercare_platform.tenancy in step 2. Re-exported so the modules that
# still import it from here keep working until they move into domains.
from aftercare_platform.tenancy import (  # noqa: F401
    UserContextViolation,
    _check_pin,
    _current_user_id,
    _pinned_user_id,
    clear_current_user,
    get_current_user,
    get_pinned_user,
    set_current_user,
    user_context,
)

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
    """Create (or bring up to date) a user's database, then seed its defaults.

    The schema comes from aftercare_platform.db.migrations, the one place every per-user
    table is defined. Channels, LLM rows and drafting templates are copied from
    BackEnd/config into any of those tables that is empty: on a new account that is all
    three, and later it repairs a seed step that failed partway.
    """
    user_db_path = get_user_db_path(user_id)

    # The seed functions below open the current user's database themselves.
    set_current_user(user_id)

    conn = sqlite3.connect(user_db_path)
    try:
        migrate(conn)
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
    finally:
        conn.close()


def ensure_user_defaults_seeded(user_id: str):
    """Run on every authenticated request: schema up to date, defaults present, and the
    default LLM provisioned with a Bifrost key.

    Cheap when there is nothing to do: one SELECT for the schema version and three
    COUNTs. init_user_database() does the schema and the seeding.
    """
    init_user_database(user_id)

    # Give the default LLM its Bifrost virtual key if it hasn't got one - including
    # for users who registered before Bifrost was configured, or whose row was reset
    # by a config resync. No-op once the row holds a key, and it never raises.
    from bifrost_manager import provision_default_llm
    provision_default_llm(user_id)
