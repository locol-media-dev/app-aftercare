"""The help page (CORE-17) matches the guide, and every Help link lands somewhere (CORE-18/19).

A Help button whose anchor is missing still opens the page, just at the top, so nobody
notices by clicking around. These checks catch it instead: the generated page must match
docs/how-to-use.md, every topic Web links to must be an id on it, and the Content
Editor's link must point at one too.
"""

import ast
import importlib.util
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

REPO_ROOT = Path(__file__).resolve().parents[2]
HELP_DIR = REPO_ROOT / "BackEnd" / "help"
WEB_SRC = REPO_ROOT / "Web" / "src"
REGENERATE = "uv run --project BackEnd python scripts/generate_help_page.py"
HELP_CALLS = {"help_button", "title_with_help", "help_url"}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def generator():
    return _load("generate_help_page", REPO_ROOT / "scripts" / "generate_help_page.py")


@pytest.fixture(scope="module")
def topics():
    # Loaded by path: helpTopics.py is pure data, so this needs no Streamlit.
    return _load("helpTopics", WEB_SRC / "aftercare-lib" / "helpTopics.py")


@pytest.fixture(scope="module")
def page():
    return (HELP_DIR / "index.html").read_text(encoding="utf-8")


def _ids(html):
    return set(re.findall(r'\bid="([^"]+)"', html))


def test_checked_in_page_matches_the_guide(generator, page):
    expected, _ = generator.build((REPO_ROOT / "docs" / "how-to-use.md").read_text(encoding="utf-8"))
    assert page == expected, f"BackEnd/help/index.html is out of date. Run: {REGENERATE}"


def test_logo_is_the_web_logo():
    assert (HELP_DIR / "locol-logo.png").read_bytes() == (WEB_SRC / "locol-logo.png").read_bytes(), \
        f"BackEnd/help/locol-logo.png is out of date. Run: {REGENERATE}"


def test_every_help_topic_is_on_the_page(topics, page):
    missing = sorted(set(topics.HELP_TOPICS) - _ids(page))
    assert not missing, f"Help topics with no anchor in docs/how-to-use.md: {missing}"
    assert topics.CONTENTS in _ids(page)


def test_every_help_call_names_a_known_topic(topics):
    unknown = []
    for path in WEB_SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in HELP_CALLS):
                continue
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value not in topics.HELP_TOPICS:
                    unknown.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} {arg.value!r}")
    assert not unknown, f"Help calls naming topics missing from helpTopics.py: {unknown}"


def test_every_plugin_action_call_names_a_known_topic(topics):
    """action_buttons(topic) sends its topic to plugins as `screen` (CORE-20), so it must be
    a real screen key, or "sidebar"."""
    unknown, calls = [], 0
    for path in WEB_SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "action_buttons"):
                continue
            calls += 1
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and arg.value not in topics.HELP_TOPICS and arg.value != "sidebar":
                    unknown.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} {arg.value!r}")
    assert calls, "no action_buttons() calls found: the check above would pass vacuously"
    assert not unknown, f"action_buttons calls naming unknown screens: {unknown}"


@pytest.mark.parametrize("editor", ["FrontEnd/src/index.html", "BackEnd/www/index.html"])
def test_content_editor_help_link(editor, page):
    html = (REPO_ROOT / editor).read_text(encoding="utf-8")
    match = re.search(r'<a id="help_link"[^>]*>', html)
    assert match, f"{editor} has no help link (rebuild FrontEnd if only the source has it)"
    link = match.group(0)
    assert 'href="/www/help/index.html#content-editor"' in link
    assert 'target="aftercare-help"' in link and "noopener" not in link
    assert "content-editor" in _ids(page)


def test_page_is_static_and_self_contained(page):
    assert "Content-Security-Policy" in page and "default-src 'none'" in page
    assert "<script" not in page
    assert "localhost" not in page
    assert not re.search(r'href="[^"#]*\.md', page)
    for href in re.findall(r'href="#([^"]*)"', page):
        assert href in _ids(page), f"#{href} does not resolve"


def test_served_without_login():
    client = TestClient(main.app)
    for url in ("/www/help/", "/www/help/index.html"):
        response = client.get(url)
        assert response.status_code == 200, url
        assert response.headers["content-type"].startswith("text/html")
        assert "App Aftercare — Help" in response.text
    assert client.get("/www/help/help.css").status_code == 200
    # The help mount sits in front of /www; the editor must still be reachable.
    assert 'id="locol_display"' in client.get("/www/index.html").text


@pytest.mark.parametrize("guide, problem", [
    ("## Table of contents\n\n[gone](#nowhere)\n", "not on the page"),
    ("## Table of contents\n\n[deploy](deploy-k8s.md)\n", "nowhere to go"),
    ("## Table of contents\n\n<!-- help:omit -->\nleft open\n", "never closed"),
    ('## Table of contents\n\n<a id="x"></a>\n\n<a id="x"></a>\n', "already used"),
    ("## Table of contents\n\n<a id='x'></a>\n", "anchors are written exactly"),
])
def test_generator_refuses_a_broken_guide(generator, guide, problem):
    with pytest.raises(generator.GuideError, match=problem):
        generator.build(guide)


def test_omitted_blocks_and_their_links_are_dropped(generator):
    html, _ = generator.build(
        "## Table of contents\n\n<!-- help:omit -->\nSee [deploy](deploy-k8s.md).\n<!-- /help:omit -->\n\nKept.\n"
    )
    assert "deploy" not in html and "Kept." in html
