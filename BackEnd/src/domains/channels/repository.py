"""D6 storage: channels, channel_tags, prompts (drafting and editor templates) and
prompt_tags, in the current user's own database (CLAUDE.md §4.2).

Every statement about these four tables lives here (04a §3: only repositories open the
database). The rules - what a valid channel or template is, which template drafts an
idea - are in model.py, service.py, channels.py and prompt.py; this module only reads
and writes rows. Table names are literals, never interpolated (CLAUDE.md §4.3).
"""
import json
import sqlite3
from contextlib import contextmanager
from typing import Iterable, List, Optional

from db_manager import get_db_connection

IntegrityError = sqlite3.IntegrityError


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


# ---- channels ------------------------------------------------------------------------

_CHANNEL_COLUMNS = "id, name, description, content_types, guidance, max_length, enabled"


def channel_rows(enabled_only: bool = False) -> List[dict]:
    """Every channel as a dict of its columns plus "tags", ordered by name."""
    sql = f"SELECT {_CHANNEL_COLUMNS} FROM channels"
    if enabled_only:
        sql += " WHERE COALESCE(enabled, 1) = 1"
    with _cursor() as cur:
        rows = [dict(r) for r in cur.execute(sql + " ORDER BY name COLLATE NOCASE ASC").fetchall()]
        tags: dict = {}
        for t in cur.execute("SELECT channel_id, tag FROM channel_tags ORDER BY id ASC").fetchall():
            tags.setdefault(t["channel_id"], []).append(t["tag"])
    for row in rows:
        row["tags"] = tags.get(row["id"], [])
    return rows


def channel_exists(channel_id: str) -> bool:
    with _cursor() as cur:
        return cur.execute("SELECT 1 FROM channels WHERE id = ?", (channel_id,)).fetchone() is not None


def channel_name_taken(name: str, except_id: str) -> bool:
    with _cursor() as cur:
        return cur.execute("SELECT 1 FROM channels WHERE lower(name) = lower(?) AND id != ?",
                           (name.strip(), except_id)).fetchone() is not None


def _replace_channel_tags(cur, channel_id: str, tags: Iterable[str]) -> None:
    cur.execute("DELETE FROM channel_tags WHERE channel_id = ?", (channel_id,))
    for tag in tags:
        tag = (tag or "").strip()
        if tag:
            cur.execute("INSERT INTO channel_tags (channel_id, tag) VALUES (?, ?)", (channel_id, tag))


def insert_channel(row: dict, tags: Iterable[str]) -> None:
    """Raises IntegrityError for a duplicate id."""
    with _cursor(commit=True) as cur:
        cur.execute("INSERT INTO channels (id, name, description, content_types, guidance, max_length, enabled) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (row["id"], row["name"], row.get("description"), row.get("content_types"),
                     row.get("guidance"), row.get("max_length"), row.get("enabled", 1)))
        _replace_channel_tags(cur, row["id"], tags)


_CHANNEL_UPDATABLE = ("name", "description", "content_types", "guidance", "max_length", "enabled")


def update_channel(channel_id: str, columns: dict, tags: Optional[Iterable[str]] = None) -> None:
    """Set the given columns (a None value stores NULL) and, if given, replace the tags."""
    assignments = [f"{c} = ?" for c in _CHANNEL_UPDATABLE if c in columns]
    values = [columns[c] for c in _CHANNEL_UPDATABLE if c in columns]
    with _cursor(commit=True) as cur:
        if assignments:
            cur.execute(f"UPDATE channels SET {', '.join(assignments)} WHERE id = ?", [*values, channel_id])
        if tags is not None:
            _replace_channel_tags(cur, channel_id, tags)


def delete_channel(channel_id: str) -> None:
    with _cursor(commit=True) as cur:
        cur.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
        cur.execute("DELETE FROM channel_tags WHERE channel_id = ?", (channel_id,))


def channel_ids_named(platform: str) -> List[dict]:
    """Channels whose name or id is `platform`, case-insensitively: [{id, name}]."""
    with _cursor() as cur:
        return [dict(r) for r in cur.execute(
            "SELECT id, name FROM channels WHERE lower(name) = lower(?) OR lower(id) = lower(?)",
            (platform, platform)).fetchall()]


# ---- templates (the prompts table) -----------------------------------------------------

def template_rows() -> List[dict]:
    """Every template as {id, name, template, tags}, ordered by name."""
    with _cursor() as cur:
        rows = [dict(r) for r in cur.execute("SELECT id, name, template FROM prompts ORDER BY name ASC").fetchall()]
        tags: dict = {}
        for t in cur.execute("SELECT prompt_id, tag FROM prompt_tags ORDER BY rowid ASC").fetchall():
            tags.setdefault(t["prompt_id"], []).append(t["tag"])
    for row in rows:
        row["tags"] = tags.get(row["id"], [])
    return rows


def template_exists(template_id: str) -> bool:
    with _cursor() as cur:
        return cur.execute("SELECT 1 FROM prompts WHERE id = ?", (template_id,)).fetchone() is not None


def _replace_template_tags(cur, template_id: str, tags: Iterable[str]) -> None:
    cur.execute("DELETE FROM prompt_tags WHERE prompt_id = ?", (template_id,))
    for tag in tags:
        cur.execute("INSERT INTO prompt_tags (prompt_id, tag) VALUES (?, ?)", (template_id, tag))


def insert_template(template_id: str, name: str, template: str, tags: Iterable[str]) -> None:
    """Raises IntegrityError for a duplicate id."""
    with _cursor(commit=True) as cur:
        cur.execute("INSERT INTO prompts (id, name, template) VALUES (?, ?, ?)", (template_id, name, template))
        _replace_template_tags(cur, template_id, tags or [])


def update_template(template_id: str, name: Optional[str], template: Optional[str],
                    tags: Optional[Iterable[str]]) -> None:
    with _cursor(commit=True) as cur:
        if name is not None:
            cur.execute("UPDATE prompts SET name = ? WHERE id = ?", (name, template_id))
        if template is not None:
            cur.execute("UPDATE prompts SET template = ? WHERE id = ?", (template, template_id))
        if tags is not None:
            _replace_template_tags(cur, template_id, tags)


def delete_template(template_id: str) -> None:
    with _cursor(commit=True) as cur:
        cur.execute("DELETE FROM prompts WHERE id = ?", (template_id,))
        cur.execute("DELETE FROM prompt_tags WHERE prompt_id = ?", (template_id,))


def templates_for_channel(channel_id: str) -> List[dict]:
    """Templates sharing a tag with the channel, as [{id, name, template, tags}]."""
    sql = """
        SELECT p.id, p.name, p.template, JSON_GROUP_ARRAY(t.tag) AS tag_array
          FROM prompts p
          JOIN prompt_tags t ON t.prompt_id = p.id
         WHERE p.id IN (SELECT pt.prompt_id FROM prompt_tags pt
                         WHERE pt.tag IN (SELECT tag FROM channel_tags WHERE channel_id = ?))
         GROUP BY p.id, p.name, p.template
         ORDER BY p.name
    """
    with _cursor() as cur:
        rows = cur.execute(sql, [channel_id]).fetchall()
    return [{"id": r["id"], "name": r["name"], "template": r["template"],
             "tags": json.loads(r["tag_array"] or "[]")} for r in rows]


def template_tagged(tags: List[str], primary_tag: str) -> Optional[dict]:
    """The template carrying one of `tags` (compared lower-case), preferring one that also
    carries `primary_tag`, then the lowest id. None when there is none."""
    if not tags:
        return None
    placeholders = ",".join("?" * len(tags))
    with _cursor() as cur:
        row = cur.execute(
            f"""
            SELECT p.id, p.name, p.template,
                   MAX(CASE WHEN t2.tag = ? THEN 1 ELSE 0 END) AS is_primary
            FROM prompts p
            JOIN prompt_tags t ON t.prompt_id = p.id
            LEFT JOIN prompt_tags t2 ON t2.prompt_id = p.id
            WHERE lower(t.tag) IN ({placeholders})
            GROUP BY p.id, p.name, p.template
            ORDER BY is_primary DESC, p.id ASC
            LIMIT 1;
            """, [primary_tag, *tags]).fetchone()
    return {"id": row["id"], "name": row["name"], "template": row["template"]} if row else None


def template_with_tag(tag: str) -> Optional[dict]:
    """The lowest-id template carrying exactly `tag`, or None."""
    with _cursor() as cur:
        row = cur.execute("SELECT p.id, p.name, p.template FROM prompts p JOIN prompt_tags t "
                          "ON t.prompt_id = p.id WHERE t.tag = ? ORDER BY p.id ASC LIMIT 1;", (tag,)).fetchone()
    return dict(row) if row else None


# ---- the seed (load_channels.py, load_prompts.py) -----------------------------------------

def seed_channels(records: List[dict], only_missing: bool) -> int:
    """Sync channels to the seed records (already encoded by the caller). With
    only_missing, insert absent ids and touch nothing else. Returns how many were added."""
    with _cursor(commit=True) as cur:
        existing = {r[0] for r in cur.execute("SELECT id FROM channels").fetchall()}
        new_ids = {r["id"] for r in records}
        for r in records:
            fields = (r.get("description"), r.get("content_types"), r.get("guidance"),
                      r.get("max_length"), r.get("enabled", 1))
            if r["id"] in existing:
                if only_missing:
                    continue
                cur.execute("UPDATE channels SET name = ?, description = ?, content_types = ?, guidance = ?, "
                            "max_length = ?, enabled = ? WHERE id = ?", (r.get("name"), *fields, r["id"]))
            else:
                cur.execute("INSERT INTO channels (id, name, description, content_types, guidance, max_length, "
                            "enabled) VALUES (?, ?, ?, ?, ?, ?, ?)", (r["id"], r.get("name"), *fields))
            cur.execute("DELETE FROM channel_tags WHERE channel_id = ?", (r["id"],))
            for tag in r.get("tags") or []:
                cur.execute("INSERT INTO channel_tags (channel_id, tag) VALUES (?, ?)", (r["id"], tag))
        removed = existing - new_ids
        if removed and not only_missing:
            marks = ",".join("?" * len(removed))
            cur.execute(f"DELETE FROM channels WHERE id IN ({marks})", list(removed))
            cur.execute(f"DELETE FROM channel_tags WHERE channel_id IN ({marks})", list(removed))
    return len(new_ids - existing)


def seed_templates(records: List[dict], only_missing: bool) -> int:
    """Sync templates to the seed records, as seed_channels does for channels."""
    with _cursor(commit=True) as cur:
        existing = {r[0] for r in cur.execute("SELECT id FROM prompts").fetchall()}
        new_ids = {r["id"] for r in records}
        for r in records:
            if r["id"] in existing:
                if only_missing:
                    continue
                cur.execute("UPDATE prompts SET name = ?, template = ? WHERE id = ?",
                            (r.get("name"), r.get("template"), r["id"]))
            else:
                cur.execute("INSERT INTO prompts (id, name, template) VALUES (?, ?, ?)",
                            (r["id"], r.get("name"), r.get("template")))
            cur.execute("DELETE FROM prompt_tags WHERE prompt_id = ?", (r["id"],))
            for tag in r.get("tags") or []:
                cur.execute("INSERT INTO prompt_tags (prompt_id, tag) VALUES (?, ?)", (r["id"], tag))
        removed = existing - new_ids
        if removed and not only_missing:
            marks = ",".join("?" * len(removed))
            cur.execute(f"DELETE FROM prompts WHERE id IN ({marks})", list(removed))
            cur.execute(f"DELETE FROM prompt_tags WHERE prompt_id IN ({marks})", list(removed))
    return len(new_ids - existing)
