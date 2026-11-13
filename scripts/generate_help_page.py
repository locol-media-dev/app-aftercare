#!/usr/bin/env python3
"""Regenerate the in-app help page (BackEnd/help/index.html) from docs/how-to-use.md.

Usage:
    uv run --project BackEnd python scripts/generate_help_page.py [--check]

The guide stays the one source: this renders it to a single static page that BackEnd
serves at /www/help/ (main.py mounts BackEnd/help there), and that every Help button in
Web and the Content Editor opens at a section anchor. help.css next to the output is
hand-written and left alone; the logo is copied from Web/src/locol-logo.png.

It is generated and committed rather than built in the Dockerfile so the image build
needs no markdown renderer and a local run has the page without an extra step. The
cost is drift, which --check catches: it writes nothing and exits 1 if anything would
change. That is what BackEnd/tests/test_help_page.py asserts too.

What the guide must follow (the script fails with file:line otherwise):
  - Section anchors the app links to are lines of their own, `<a id="name"></a>`,
    followed by a blank line. GitHub renders them invisibly; here they become
    `.help-anchor` markers so the next element can be highlighted with :target.
  - Developer-only material (localhost addresses, links to other docs) sits between
    `<!-- help:omit -->` and `<!-- /help:omit -->`. It stays on GitHub, not on the page.
  - Outside those blocks, links are external (http/https/mailto) or `#fragment`s that
    exist on the page. A link to another .md file has nowhere to go once rendered.
"""

import argparse
import html
import os
import re
import shutil
import sys
import unicodedata

from markdown_it import MarkdownIt
from markdown_it.token import Token

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDE = os.path.join(REPO_ROOT, "docs", "how-to-use.md")
HELP_DIR = os.path.join(REPO_ROOT, "BackEnd", "help")
OUTPUT = os.path.join(HELP_DIR, "index.html")
LOGO_SOURCE = os.path.join(REPO_ROOT, "Web", "src", "locol-logo.png")
LOGO = os.path.join(HELP_DIR, "locol-logo.png")

TITLE = "Locol Content AI — Help"
TOC_ID = "table-of-contents"
# No scripts, no inline styles, nothing from another origin. The page is public and
# static; this keeps it that way even if someone pastes HTML into the guide, and it is
# also why the Help links can leave out rel="noopener" (CORE-18).
CSP = "default-src 'none'; style-src 'self'; img-src 'self'"

OMIT_START = "<!-- help:omit -->"
OMIT_END = "<!-- /help:omit -->"
ANCHOR_LINE = re.compile(r'^<a id="([a-z0-9-]+)"></a>$')
ANCHOR_PARAGRAPH = re.compile(r'<p><a id="([a-z0-9-]+)"></a></p>\n')
EXTERNAL = ("http://", "https://", "mailto:")


class GuideError(Exception):
    pass


def github_slug(text, seen):
    """The id GitHub gives a heading, so the guide's own table of contents works here.

    Lowercase; drop everything but letters, digits, spaces, hyphens and underscores
    (emoji and dashes go, the spaces around them stay); spaces become hyphens. Repeats
    get -1, -2, ... as on GitHub.
    """
    kept = "".join(
        c for c in text.lower()
        if c in " -_" or unicodedata.category(c)[0] in ("L", "N")
    )
    slug = kept.replace(" ", "-")
    if slug in seen:
        seen[slug] += 1
        slug = f"{slug}-{seen[slug]}"
    else:
        seen[slug] = 0
    return slug


def strip_omitted(source):
    """Blank out omitted blocks line for line, so error line numbers still match the file."""
    lines = source.split("\n")
    omitting = None
    for number, line in enumerate(lines, start=1):
        marker = line.strip()
        if marker == OMIT_START:
            if omitting:
                raise GuideError(f"{number}: {OMIT_START} inside the block opened at line {omitting}")
            omitting = number
        if omitting:
            lines[number - 1] = ""
        if marker == OMIT_END:
            if not omitting:
                raise GuideError(f"{number}: {OMIT_END} with no {OMIT_START}")
            omitting = None
    if omitting:
        raise GuideError(f"{omitting}: {OMIT_START} is never closed")
    return "\n".join(lines)


def _inline_text(token):
    return "".join(child.content for child in token.children or [] if child.type in ("text", "code_inline"))


def render(source):
    """Return (body_html, ids) for the guide, or raise GuideError naming every problem."""
    errors = []
    ids = {}

    def claim(identifier, line):
        if identifier in ids:
            errors.append(f"{line}: id '{identifier}' is already used at line {ids[identifier]}")
        else:
            ids[identifier] = line

    for number, line in enumerate(source.split("\n"), start=1):
        if line.startswith("<a id="):
            match = ANCHOR_LINE.match(line.strip())
            if not match:
                errors.append(f'{number}: anchors are written exactly <a id="lowercase-name"></a>')
            else:
                claim(match.group(1), number)

    md = MarkdownIt("commonmark", {"html": True}).enable("table")
    tokens = md.parse(source)
    seen = {}
    links = []
    h2_count = 0
    for index, token in enumerate(tokens):
        line = token.map[0] + 1 if token.map else 0
        if token.type == "heading_open":
            slug = github_slug(_inline_text(tokens[index + 1]), seen)
            token.attrSet("id", slug)
            claim(slug, line)
            if token.tag == "h2":
                h2_count += 1
                token.meta["back_link"] = h2_count > 2   # not before the contents, nor the first section
        if token.type == "inline":
            for child in token.children or []:
                if child.type == "link_open":
                    links.append((child.attrGet("href") or "", line))

    for href, line in links:
        if href.startswith(EXTERNAL):
            continue
        if href.startswith("#"):
            if href[1:] not in ids:
                errors.append(f"{line}: link to '{href}', which is not on the page")
        else:
            errors.append(
                f"{line}: link to '{href}' has nowhere to go on the help page; "
                f"wrap it in {OMIT_START} ... {OMIT_END} or link to a #section"
            )
    if errors:
        raise GuideError("\n".join(errors))

    def back_link():
        token = Token("html_block", "", 0)
        token.content = f'<p class="back"><a href="#{TOC_ID}">Back to contents</a></p>\n'
        return token

    with_back_links = []
    for token in tokens:
        if token.type == "heading_open" and token.meta.get("back_link"):
            # Sit above the <hr> that closes each section when there is one.
            at = len(with_back_links) - 1 if with_back_links and with_back_links[-1].type == "hr" else len(with_back_links)
            with_back_links.insert(at, back_link())
        with_back_links.append(token)
    with_back_links.append(back_link())
    body = md.renderer.render(with_back_links, md.options, {})

    body = ANCHOR_PARAGRAPH.sub(r'<a class="help-anchor" id="\1"></a>\n', body)
    # Wide tables scroll inside their own box, not the page, on a phone.
    body = body.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")
    return body, ids


def build(source):
    body, ids = render(strip_omitted(source))
    if TOC_ID not in ids:
        raise GuideError(f"the guide needs a '## Table of contents' heading (id {TOC_ID})")
    page = f"""<!doctype html>
<!-- Generated from docs/how-to-use.md by scripts/generate_help_page.py. Edit the guide, not this file. -->
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<meta name="robots" content="noindex">
<title>{html.escape(TITLE)}</title>
<link rel="stylesheet" href="help.css">
</head>
<body>
<header class="site">
<img src="locol-logo.png" alt="" width="36" height="37">
<span>{html.escape(TITLE)}</span>
</header>
<main>
{body}</main>
</body>
</html>
"""
    return page, ids


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="Report drift without writing")
    args = parser.parse_args()

    with open(GUIDE, encoding="utf-8") as f:
        source = f.read()
    try:
        page, _ = build(source)
    except GuideError as e:
        for problem in str(e).splitlines():
            print(f"docs/how-to-use.md:{problem}", file=sys.stderr)
        sys.exit(2)

    changed = []
    current = open(OUTPUT, encoding="utf-8").read() if os.path.exists(OUTPUT) else None
    if current != page:
        changed.append("BackEnd/help/index.html")
        if not args.check:
            os.makedirs(HELP_DIR, exist_ok=True)
            with open(OUTPUT, "w", encoding="utf-8", newline="\n") as f:
                f.write(page)
    with open(LOGO_SOURCE, "rb") as f:
        logo = f.read()
    if not os.path.exists(LOGO) or open(LOGO, "rb").read() != logo:
        changed.append("BackEnd/help/locol-logo.png")
        if not args.check:
            shutil.copyfile(LOGO_SOURCE, LOGO)

    for relative in changed:
        print(f"{'would update' if args.check else 'updated'}: {relative}")
    if not changed:
        print("BackEnd/help/ is up to date")
    if args.check and changed:
        sys.exit(1)


if __name__ == "__main__":
    main()
