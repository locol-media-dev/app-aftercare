"""Drafts as Markdown for AI assistants, and back again (CORE-36, CORE-40).

Drafts are stored as HTML (query_history.raw_output) plus a Quill Delta. An assistant
works better with Markdown, so the MCP tools convert. Only the small tag set Quill and
the drafting prompts produce needs handling - p, h1-h3, strong/b, em/i, u, s, a, br,
ul/ol/li, blockquote, code - so this is a short converter over BeautifulSoup (already a
dependency, bs4) rather than a general-purpose library. Anything else is reduced to its
text, which is the safe failure for content we didn't write.

markdown_to_html() goes the other way for drafts an assistant saves (CORE-40).
"""

import re
from typing import List

from bs4 import BeautifulSoup, NavigableString, Tag

_BLANK_LINES = re.compile(r"\n{3,}")
_MD_SPECIAL = re.compile(r"([\\`*_\[\]#])")


def _escape(text: str) -> str:
    """Escape the characters that would otherwise turn draft text into Markdown syntax."""
    return _MD_SPECIAL.sub(r"\\\1", text)


def _inline(node) -> str:
    if isinstance(node, NavigableString):
        return _escape(str(node))
    if not isinstance(node, Tag):
        return ""
    inner = "".join(_inline(child) for child in node.children)
    name = node.name
    if name in ("strong", "b"):
        return f"**{inner}**" if inner.strip() else inner
    if name in ("em", "i"):
        return f"*{inner}*" if inner.strip() else inner
    if name == "s":
        return f"~~{inner}~~" if inner.strip() else inner
    if name == "code":
        return f"`{node.get_text()}`"
    if name == "a":
        href = (node.get("href") or "").strip()
        return f"[{inner}]({href})" if href else inner
    if name == "br":
        return "  \n"
    return inner  # u, span and anything unexpected: keep the text


def _block(node, out: List[str]) -> None:
    if isinstance(node, NavigableString):
        text = str(node).strip()
        if text:
            out.append(_escape(text))
        return
    if not isinstance(node, Tag):
        return
    name = node.name
    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        level = int(name[1])
        out.append(f"{'#' * level} {_inline(node).strip()}")
    elif name in ("ul", "ol"):
        items = []
        for index, li in enumerate(node.find_all("li", recursive=False), start=1):
            marker = f"{index}." if name == "ol" else "-"
            items.append(f"{marker} {_inline(li).strip()}")
        if items:
            out.append("\n".join(items))
    elif name == "blockquote":
        text = _inline(node).strip()
        if text:
            out.append("\n".join(f"> {line}" for line in text.splitlines()))
    elif name in ("p", "div", "li"):
        text = _inline(node).strip()
        if text:
            out.append(text)
    elif name in ("html", "body", "section", "article"):
        for child in node.children:
            _block(child, out)
    else:
        text = _inline(node).strip()
        if text:
            out.append(text)


def html_to_markdown(html: str) -> str:
    """Markdown for a stored draft. Empty in, empty out."""
    if not html or not str(html).strip():
        return ""
    soup = BeautifulSoup(str(html), "html.parser")
    out: List[str] = []
    for child in soup.children:
        _block(child, out)
    return _BLANK_LINES.sub("\n\n", "\n\n".join(out)).strip()


def html_to_text(html: str) -> str:
    """Plain text for a stored draft, paragraphs separated by blank lines."""
    if not html or not str(html).strip():
        return ""
    soup = BeautifulSoup(str(html), "html.parser")
    blocks = [b.get_text(" ", strip=True) for b in soup.find_all(["p", "h1", "h2", "h3", "li", "blockquote"])]
    text = "\n\n".join(b for b in blocks if b) or soup.get_text(" ", strip=True)
    return _BLANK_LINES.sub("\n\n", text).strip()


def markdown_to_html(markdown: str) -> str:
    """HTML for a draft an assistant saves as Markdown (CORE-40).

    CommonMark plus strikethrough, with raw HTML in the input **escaped**, not passed
    through: a Markdown draft can't smuggle a script or an iframe into the stored HTML.
    The result goes through quill_html_to_delta like a generated draft, which keeps only
    the tags the editor understands.
    """
    from markdown_it import MarkdownIt
    if not markdown or not str(markdown).strip():
        return ""
    md = MarkdownIt("commonmark", {"html": False}).enable("strikethrough")
    return md.render(str(markdown)).strip()
