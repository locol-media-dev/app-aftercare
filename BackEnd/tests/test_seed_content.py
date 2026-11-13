"""CORE-29: the shipped channels and templates, and the tag scheme they follow.

These read the real seed under config/default so a bad edit to the YAML fails here,
not in front of a user.
"""

import json
import re
from pathlib import Path

import pytest
import yaml

from prompt import DRAFT_PLACEHOLDERS, get_prompt_templates

SEED = Path(__file__).resolve().parents[1] / "config" / "default"
EDITOR_PLACEHOLDERS = ("Content", "Additional_Context", "Prefered_Length")
CATEGORY_TAGS = {"Social", "Owned"}
SOCIAL_CHANNELS = {"Reddit", "LinkedIn", "Facebook", "X"}
OWNED_CHANNELS = {"Blog", "Newsletter"}


def _records(kind):
    records = []
    for path in sorted((SEED / kind).glob("*.yaml")):
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if isinstance(doc, dict):
                records.append(doc)
            elif isinstance(doc, list):
                records.extend(doc)
    return records


CHANNELS = _records("channels")
PROMPTS = _records("promptTemplates")


def _is_draft(prompt):
    return any(str(t).startswith("platform:") for t in prompt.get("tags", []))


def test_six_channels_with_guidance():
    assert {c["name"] for c in CHANNELS} == SOCIAL_CHANNELS | OWNED_CHANNELS
    for channel in CHANNELS:
        assert channel.get("description"), channel["id"]
        assert channel.get("content_types"), channel["id"]
        assert channel.get("guidance"), channel["id"]


def test_each_channel_has_its_name_tag_and_exactly_one_category():
    for channel in CHANNELS:
        tags = set(channel["tags"])
        assert channel["name"] in tags, channel["id"]
        categories = tags & CATEGORY_TAGS
        assert len(categories) == 1, (channel["id"], tags)
        expected = "Social" if channel["name"] in SOCIAL_CHANNELS else "Owned"
        assert categories == {expected}, channel["id"]


def test_every_channel_has_one_primary_drafting_template():
    for channel in CHANNELS:
        tag = f"platform:{channel['name']}"
        matches = [p for p in PROMPTS if tag in p.get("tags", [])]
        assert len(matches) == 1, (channel["name"], [p["id"] for p in matches])
        assert "draft:primary" in matches[0]["tags"]


def test_exactly_one_generic_template():
    assert [p["id"] for p in PROMPTS if "platform:*" in p.get("tags", [])] == ["projectgengeneric"]


@pytest.mark.parametrize("prompt", PROMPTS, ids=[p["id"] for p in PROMPTS])
def test_templates_use_only_known_placeholders(prompt):
    allowed = DRAFT_PLACEHOLDERS if _is_draft(prompt) else EDITOR_PLACEHOLDERS
    text = prompt["template"].replace("{{", "").replace("}}", "")
    fields = re.findall(r"\{([^{}]*)\}", text)
    assert set(fields) <= set(allowed), set(fields) - set(allowed)
    # No stray single braces left once the fields are removed.
    assert "{" not in re.sub(r"\{[^{}]*\}", "", text)
    assert "}" not in re.sub(r"\{[^{}]*\}", "", text)


def test_social_templates_name_no_channel():
    names = re.compile(r"reddit|subreddit|linkedin|facebook|\bX\b|tweet|hashtag", re.I)
    for prompt in PROMPTS:
        if "Social" in prompt.get("tags", []):
            assert not names.search(prompt["template"]), prompt["id"]
            assert not names.search(prompt["name"]), prompt["id"]


def test_old_reddit_tagged_social_templates_are_gone():
    ids = {p["id"] for p in PROMPTS}
    assert not ids & {"reddit_narrative", "reddit_question"}
    by_id = {p["id"]: p for p in PROMPTS}
    assert "Social" not in by_id["reddit_ama"]["tags"]
    assert "Social" not in by_id["reddit_deep_dive"]["tags"]


def _editor_template_names(channel_id):
    return {row["name"] for row in json.loads(get_prompt_templates(channel_id))}


def test_editor_templates_for_linkedin(user_db):
    names = _editor_template_names("linkedin")
    assert {"First-person Narrative", "Open Ended Question", "LinkedIn - Lesson Learned"} <= names
    assert "Reddit AMA Introduction" not in names


def test_editor_templates_for_reddit_keep_all_four(user_db):
    names = _editor_template_names("reddit")
    assert {"Reddit AMA Introduction", "Deep Dive Reddit Post",
            "First-person Narrative", "Open Ended Question"} <= names


def test_editor_templates_for_blog_have_no_social_ones(user_db):
    names = _editor_template_names("blog")
    assert "First-person Narrative" not in names
    assert {"Blog - How-to Guide", "Owned - Story to Lesson"} <= names
