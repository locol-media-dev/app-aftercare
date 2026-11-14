"""Which screen a user lands on after logging in (CORE-47).

Kept in the per-user user_settings table next to pipeline_llm_id (llm_selection.py),
so it is one user's alone and follows them to any device.

The value is a fixed token, never a URL or a page path: Web maps "hot_list" to a page
it registered itself. A row holding anything else - written by hand, or by a later
version that knows more pages - reads back as "home", so a bad value can only ever
mean the screen everyone gets today.

One narrow function pair per setting, on purpose, rather than a generic key/value
route: a generic route would offer pipeline_llm_id and every future key through a
second door with none of their own validation.
"""

from db_manager import get_db_connection

SETTING_KEY = "start_page"
DEFAULT_START_PAGE = "home"
ALLOWED_START_PAGES = ("home", "hot_list")


def get_start_page() -> dict:
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM user_settings WHERE key = ?", (SETTING_KEY,))
        row = cursor.fetchone()
    finally:
        conn.close()
    value = row[0] if row else None
    return {"start_page": value if value in ALLOWED_START_PAGES else DEFAULT_START_PAGE}


def set_start_page(page: str) -> dict:
    """Save the start page. The route's Literal type has already refused anything else;
    the check here keeps the module safe to call from elsewhere."""
    if page not in ALLOWED_START_PAGES:
        raise ValueError(f"Unknown start page {page!r}")
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO user_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (SETTING_KEY, page),
        )
        conn.commit()
    finally:
        conn.close()
    return get_start_page()
