"""D3 drafting: the DraftVersion entity and the rules every version obeys (04a §2.3).

- A version is append-only, and only for an idea that exists (BR-DRAFT-01).
- Its HTML is restricted to the tag set Quill and the drafting prompts use (BR-DRAFT-02),
  checked when the version is written, so nothing read back (the idea card, the editor,
  an assistant over MCP) ever carries model output beyond that set (CLAUDE.md §4.6).
- `origin` says how it was made (fixes L-07, the guessed provenance of query_history).
- The current draft is the newest version for the idea, whatever its channel (fixes L-06,
  where the card, the editor and MCP each had their own idea of "current").
"""
import json
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Comment, Tag

ORIGINS = (
    "generated",            # the web app's draft batch
    "revised",              # the Content Editor's re-prompt
    "manual",               # saved by hand in the editor
    "assistant_generated",  # MCP generate_drafts
    "assistant_revised",    # MCP revise_draft
    "assistant_saved",      # MCP save_draft
)

MAX_HTML_CHARS = 200_000
MAX_PROMPT_CHARS = 20_000

ALLOWED_TAGS = {"p", "h1", "h2", "h3", "strong", "b", "em", "i", "u", "s", "a", "br",
                "ul", "ol", "li", "blockquote", "code", "pre"}
# Removed with everything inside them; any other unknown tag is unwrapped to its text.
DROPPED_TAGS = {"script", "style", "iframe", "object", "embed", "noscript", "template",
                "head", "title", "meta", "link", "svg", "math", "form", "input",
                "button", "select", "textarea"}
SAFE_SCHEMES = {"http", "https", "mailto"}


def restrict_html(html: str) -> str:
    """Reduce HTML to ALLOWED_TAGS with no attributes except a safe <a href>."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for tag in soup.find_all(list(DROPPED_TAGS)):
        tag.decompose()
    for tag in list(soup.find_all(True)):
        if not isinstance(tag, Tag) or tag.decomposed:
            continue
        if tag.name not in ALLOWED_TAGS:
            tag.unwrap()
            continue
        href = tag.get("href") if tag.name == "a" else None
        tag.attrs = {}
        if href:
            scheme = urlparse(href.strip()).scheme.lower()
            if scheme in SAFE_SCHEMES:
                tag["href"] = href.strip()
    return str(soup).strip()


@dataclass
class DraftVersion:
    id: str
    project_id: str
    idea_id: str
    channel_id: str
    origin: str
    html: str
    delta: List[dict] = field(default_factory=list)
    template_id: Optional[str] = None
    llm_id: Optional[str] = None
    voice_id: Optional[str] = None
    instruction: Optional[str] = None
    created_at: str = ""

    def to_dict(self) -> dict:
        """The wire shape (REST and the editor). Never the prompt that produced it: a
        draft batch's prompt carries the user's whole survey (DRAFT-FR-012)."""
        return {
            "id": self.id,
            "project_id": self.project_id,
            "idea_id": self.idea_id,
            "channel_id": self.channel_id,
            "origin": self.origin,
            "html": self.html,
            "delta": self.delta,
            "template_id": self.template_id,
            "llm_id": self.llm_id,
            "voice_id": self.voice_id,
            "created_at": self.created_at,
        }


def parse_delta(value) -> List[dict]:
    """A Quill Delta as a list of ops: accepts the list, {"ops": [...]}, or their JSON."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except ValueError:
            return []
    if isinstance(value, dict):
        value = value.get("ops", [])
    return [op for op in value if isinstance(op, dict)] if isinstance(value, list) else []
