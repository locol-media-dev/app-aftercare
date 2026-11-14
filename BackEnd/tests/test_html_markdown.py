"""html_markdown: drafts as Markdown and text for AI assistants (CORE-36)."""

from html_markdown import html_to_markdown, html_to_text


def test_quill_tag_set():
    html = (
        "<h1>Title</h1><h2>Sub</h2>"
        "<p>Plain <strong>bold</strong> <em>it</em> <u>under</u> <s>gone</s> "
        "<a href=\"https://example.com\">link</a><br>next</p>"
        "<ul><li>one</li><li>two</li></ul>"
        "<ol><li>first</li><li>second</li></ol>"
        "<blockquote>quoted</blockquote>"
    )
    assert html_to_markdown(html) == (
        "# Title\n\n## Sub\n\n"
        "Plain **bold** *it* under ~~gone~~ [link](https://example.com)  \nnext\n\n"
        "- one\n- two\n\n1. first\n2. second\n\n> quoted"
    )


def test_nested_emphasis_and_escaping():
    assert html_to_markdown("<p><strong>a <em>b</em></strong> 2*3 [x]</p>") == "**a *b*** 2\\*3 \\[x\\]"


def test_empty_and_plain():
    assert html_to_markdown("") == "" and html_to_markdown(None) == ""
    assert html_to_markdown("just text") == "just text"


def test_unknown_tags_keep_their_text_only():
    assert html_to_markdown("<p>ok <script>alert(1)</script></p>") == "ok alert(1)"


def test_text():
    assert html_to_text("<h2>Fire</h2><p>Second <b>para</b></p><ul><li>x</li></ul>") == "Fire\n\nSecond para\n\nx"
