import re
import sqlite3
from sqlite3 import Error
import json
from db_manager import get_db_connection

def prompt_rag(question,context):
    template = f"""

        You are an assistant for generating content. 
        Use the following pieces of retrieved context to answer the question.
        If you don't know the answer, say that you don't know.

        Generate output in HTML format using only p, b,i,em,u,a,ul,ol,br,h1,h2 elements.
        Return only the content itself: no introduction or commentary about what you
        wrote, and no markdown code fences.

        Question: {question}
        Context: {context}
        """
    
    return template

def prompt(question):
    template =  f"""
        You are an assistant for generating content. 
        If you don't know the answer, use your general knowledge or search the web.

        Generate output in HTML format using only p, b,i,em,u,a,ul,ol,br,h1,h2 elements.
        Return only the content itself: no introduction or commentary about what you
        wrote, and no markdown code fences.

        Question: {question}
        """
    return template


def templates_for_channel(channel_id: str) -> list:
    """The templates sharing a tag with the channel, as [{id, name, template, tags}].

    The Content Editor lists these (GET /api/v2/channels/{id}/templates) and the
    assistant's revise picks from them. Before step 6 the route returned this as a JSON
    *string* inside the JSON body, with each template's tags a JSON string again
    (TMPL-API-001, benchmark A-027)."""
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    sql = """
        SELECT p.id, p.name, p.template, JSON_GROUP_ARRAY(t.tag) AS tag_array
          FROM prompts p
          JOIN prompt_tags t ON t.prompt_id = p.id
         WHERE p.id IN (SELECT pt.prompt_id FROM prompt_tags pt
                         WHERE pt.tag IN (SELECT tag FROM channel_tags WHERE channel_id = ?))
         GROUP BY p.id, p.name, p.template
         ORDER BY p.name
    """
    try:
        rows = conn.execute(sql, [channel_id]).fetchall()
    finally:
        conn.close()
    return [{"id": r["id"], "name": r["name"], "template": r["template"],
             "tags": json.loads(r["tag_array"] or "[]")} for r in rows]

# Tag conventions for drafting templates (CORE-28). Any other tag - a channel's own name
# tag, a category such as Social/Owned, or tone:... - marks an editor template instead.
GENERIC_PLATFORM_TAG = "platform:*"
PRIMARY_DRAFT_TAG = "draft:primary"

# The placeholders a drafting template is filled with. Anything else in braces is left
# exactly as written rather than raising, so an editor-style {Content} or literal JSON
# braces can never fail a whole batch.
DRAFT_PLACEHOLDERS = ("Title", "Description", "Goal", "Platform", "ContentType",
                      "ChannelGuidance", "MaxLength")

# A str.format field such as {Title.__class__} or {Title[0]} reaches into the value it
# is given. The values are plain strings, so the exposure is small, but nothing a
# template author writes should be able to do it: such templates are refused at save.
_UNSAFE_FIELD = re.compile(r"\{[^{}]*[.\[][^{}]*\}")


def unsafe_template_fields(template: str) -> list:
    """Return the {…} fields in a template that use attribute or index access.

    Doubled braces ({{ … }}) are literal text to str.format, so they are removed
    before looking.
    """
    if not template:
        return []
    literal_free = template.replace("{{", "").replace("}}", "")
    return _UNSAFE_FIELD.findall(literal_free)


class _LeaveUnknown(dict):
    """format_map() mapping that writes an unknown {Name} back out unchanged."""

    def __missing__(self, key):
        return "{" + key + "}"


_PLAIN_FIELD = re.compile(r"\{(\w+)\}")


def fill_draft_template(template: str, values: dict) -> str:
    """Fill a drafting template, leaving unsupplied placeholders as written.

    format_map() handles {{ }} escapes, but raises on a lone '{' or '}' - a stray brace
    or a JSON example a user typed into a template. Then this falls back to replacing
    only plain {Name} fields it was given, so the draft is still produced.
    """
    try:
        return template.format_map(_LeaveUnknown(values))
    except ValueError:
        return _PLAIN_FIELD.sub(
            lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0),
            template,
        )


def resolve_draft_template(platform):
    """
    Pick the drafting template for an idea's platform (CORE-28).

    Order:
      1. a template tagged platform:<channel name> or platform:<channel id>, matched
         case-insensitively - if several, the one tagged draft:primary, then lowest id;
      2. otherwise the template tagged platform:* (the generic fallback).

    The channel is looked up by name or id so an idea created before a channel was
    renamed still finds that channel's templates through its id.

    Returns:
        (template_row, is_fallback) - template_row is a dict with id, name, template,
        or (None, False) when neither a channel template nor the fallback exists.
    """
    platform = (platform or "").strip()
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        candidates = {platform.lower()} if platform else set()
        if platform:
            cur.execute(
                "SELECT id, name FROM channels WHERE lower(name) = lower(?) OR lower(id) = lower(?)",
                (platform, platform),
            )
            for row in cur.fetchall():
                candidates.add((row["id"] or "").lower())
                candidates.add((row["name"] or "").lower())

        tags = [f"platform:{c}" for c in candidates if c]
        if tags:
            placeholders = ",".join("?" * len(tags))
            cur.execute(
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
                """,
                [PRIMARY_DRAFT_TAG, *tags],
            )
            row = cur.fetchone()
            if row:
                return {"id": row["id"], "name": row["name"], "template": row["template"]}, False

        cur.execute(
            """
            SELECT p.id, p.name, p.template FROM prompts p
            JOIN prompt_tags t ON t.prompt_id = p.id
            WHERE t.tag = ?
            ORDER BY p.id ASC LIMIT 1;
            """,
            (GENERIC_PLATFORM_TAG,),
        )
        row = cur.fetchone()
        if row:
            return dict(row), True
        return None, False
    except Error as e:
        print(f"Error resolving drafting template for platform {platform}: {e}")
        return None, False
    finally:
        conn.close()