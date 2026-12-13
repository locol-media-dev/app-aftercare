"""D7 storage: the `llms` rows and the per-user pipeline LLM choice (user_settings), in
the current user's own database - plus the two by-path statements Bifrost provisioning
runs against a user's file outside a request (bifrost_manager.py).

Every statement about these tables lives here (04a §3). API keys are stored as the
caller gives them (already Fernet-encrypted, CLAUDE.md §4.4); this module never
encrypts, decrypts or masks.
"""
import sqlite3
from contextlib import contextmanager
from typing import List, Optional

from db_manager import get_db_connection

IntegrityError = sqlite3.IntegrityError
DatabaseError = sqlite3.Error

_COLUMNS = "id, name, APIstyle, APIkey, APIurl, model"
_UPDATABLE = ("name", "APIstyle", "APIkey", "APIurl", "model")
PIPELINE_SETTING = "pipeline_llm_id"


@contextmanager
def _cursor(commit: bool = False):
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        yield cur
        if commit:
            conn.commit()
    finally:
        conn.close()


def llm_rows() -> List[dict]:
    """Every LLM row (key still encrypted), ordered by name."""
    with _cursor() as cur:
        return [dict(r) for r in cur.execute(f"SELECT {_COLUMNS} FROM llms ORDER BY name ASC").fetchall()]


def llm_row(llm_id: str) -> Optional[dict]:
    with _cursor() as cur:
        row = cur.execute(f"SELECT {_COLUMNS} FROM llms WHERE id = ?", (llm_id,)).fetchone()
    return dict(row) if row else None


def insert_llm(row: dict) -> None:
    """Raises IntegrityError for a duplicate id."""
    with _cursor(commit=True) as cur:
        cur.execute(f"INSERT INTO llms ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                    (row["id"], row["name"], row.get("APIstyle"), row.get("APIkey"),
                     row.get("APIurl"), row.get("model")))


def update_llm(llm_id: str, columns: dict) -> None:
    sets = [c for c in _UPDATABLE if c in columns]
    if not sets:
        return
    with _cursor(commit=True) as cur:
        cur.execute(f"UPDATE llms SET {', '.join(c + ' = ?' for c in sets)} WHERE id = ?",
                    [columns[c] for c in sets] + [llm_id])


def delete_llm(llm_id: str) -> None:
    with _cursor(commit=True) as cur:
        cur.execute("DELETE FROM llms WHERE id = ?", (llm_id,))


# ---- the pipeline choice (llm_selection.py) ---------------------------------------------

def get_setting(key: str) -> Optional[str]:
    with _cursor() as cur:
        row = cur.execute("SELECT value FROM user_settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(key: str, value: str) -> None:
    with _cursor(commit=True) as cur:
        cur.execute("INSERT INTO user_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


# ---- the seed (load_llms.py) --------------------------------------------------------------

def stored_keys() -> List[tuple]:
    """[(id, encrypted APIkey)] for every row: the seed sync leaves gateway-provisioned rows' keys alone."""
    with _cursor() as cur:
        return [(r[0], r[1]) for r in cur.execute("SELECT id, APIkey FROM llms").fetchall()]


def apply_seed(records: List[dict], provisioned_ids: set, only_missing: bool) -> int:
    """Sync rows to the seed records (keys already encrypted). A provisioned row only gets
    its name updated. With only_missing, insert absent ids and touch nothing else."""
    with _cursor(commit=True) as cur:
        existing = {r[0] for r in cur.execute("SELECT id FROM llms").fetchall()}
        new_ids = {r["id"] for r in records}
        for r in records:
            if r["id"] in existing:
                if only_missing:
                    continue
                if r["id"] in provisioned_ids:
                    cur.execute("UPDATE llms SET name = ? WHERE id = ?", (r["name"], r["id"]))
                else:
                    cur.execute("UPDATE llms SET name = ?, APIstyle = ?, APIkey = ?, APIurl = ?, model = ? "
                                "WHERE id = ?", (r["name"], r["APIstyle"], r["APIkey"], r["APIurl"],
                                                 r["model"], r["id"]))
            else:
                cur.execute(f"INSERT INTO llms ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                            (r["id"], r["name"], r["APIstyle"], r["APIkey"], r["APIurl"], r["model"]))
        removed = existing - new_ids
        if removed and not only_missing:
            cur.execute(f"DELETE FROM llms WHERE id IN ({','.join('?' * len(removed))})", list(removed))
    return len(new_ids - existing)


# ---- Bifrost provisioning (by path: runs for a user outside their request) -----------------

def marker_rows_at(user_db_path: str, marker_name: str) -> List[tuple]:
    """[(id, encrypted APIkey, model)] for rows called `marker_name` in that user's file."""
    conn = sqlite3.connect(user_db_path)
    try:
        return conn.execute("SELECT id, APIkey, model FROM llms WHERE name = ?", (marker_name,)).fetchall()
    finally:
        conn.close()


def point_at_gateway(user_db_path: str, llm_id: str, encrypted_key: str, api_url: str, model: str) -> None:
    """One statement, so the row is never left half-provisioned."""
    conn = sqlite3.connect(user_db_path)
    try:
        conn.execute("UPDATE llms SET APIkey = ?, APIstyle = 'openai', APIurl = ?, model = ? WHERE id = ?",
                     (encrypted_key, api_url, model, llm_id))
        conn.commit()
    finally:
        conn.close()
