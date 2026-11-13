"""CORE-30: no channel is written into the application's code.

Channels are seed data (BackEnd/config/), and everything channel-specific - names,
content types, writing guidance - must come from a user's channel rows. This fails if a
channel's name shows up in BackEnd, Web or FrontEnd source, so one can't creep back
into a prompt, a label or an example.

What is scanned: tracked source files (by extension) under BackEnd/src, Web/src and
FrontEnd/src. Not scanned, deliberately: seed data (BackEnd/config/), question sets
(Web/question-sets/), docs, tests and QualityAssurance (test data may name a real
seeded channel), and compiled or generated files.
"""

import re
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SCANNED_DIRS = ("BackEnd/src", "Web/src", "FrontEnd/src")
SOURCE_SUFFIXES = {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".json", ".yaml", ".yml"}
SKIP_PARTS = {"__pycache__", "node_modules", "build", "dist"}

# Channel names that are ordinary words would match normal prose ("X", "blog posts",
# "newsletter"), so they are not searched for. Their absence from the code is kept by
# review and by the prompts' tests instead.
COMMON_WORD_CHANNELS = {"x", "blog", "newsletter"}

# Always searched for, whether or not it is a channel name.
EXTRA_TERMS = {"subreddit"}

# file path (relative to the repo, forward slashes) -> reason. Every entry must say why.
ALLOWLIST: dict = {}


def _channel_terms() -> set:
    terms = set(EXTRA_TERMS)
    for path in (REPO / "BackEnd" / "config" / "default" / "channels").glob("*.yaml"):
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            for record in (doc if isinstance(doc, list) else [doc]):
                if isinstance(record, dict):
                    for value in (record.get("id"), record.get("name")):
                        if value and str(value).lower() not in COMMON_WORD_CHANNELS:
                            terms.add(str(value).lower())
    return terms


def _source_files() -> list:
    try:
        out = subprocess.run(["git", "ls-files", *SCANNED_DIRS], cwd=REPO,
                             capture_output=True, text=True, check=True).stdout
        paths = [REPO / line for line in out.splitlines() if line]
    except (OSError, subprocess.CalledProcessError):
        paths = [p for d in SCANNED_DIRS for p in (REPO / d).rglob("*") if p.is_file()]
    return [p for p in paths
            if p.suffix.lower() in SOURCE_SUFFIXES
            and not SKIP_PARTS & set(p.relative_to(REPO).parts)
            and p.is_file()]


def test_terms_come_from_the_seed():
    terms = _channel_terms()
    assert {"reddit", "linkedin", "facebook", "subreddit"} <= terms
    assert not terms & COMMON_WORD_CHANNELS


def _pattern():
    return re.compile(r"\b(" + "|".join(re.escape(t) for t in sorted(_channel_terms())) + r")",
                      re.IGNORECASE)


def test_the_guard_catches_a_channel_name(tmp_path):
    """Proves the scan isn't vacuous, without touching the repo."""
    planted = tmp_path / "prompt.py"
    planted.write_text('PROMPT = "Write a Reddit post for r/foo"\nOK = "X marks the spot"\n',
                       encoding="utf-8")
    lines = planted.read_text(encoding="utf-8").splitlines()
    assert [bool(_pattern().search(line)) for line in lines] == [True, False]
    assert _pattern().search("find the right subreddits")
    assert _pattern().search("platform: linkedin")
    assert len(_source_files()) > 50


def test_no_channel_names_in_application_code():
    pattern = _pattern()
    hits = []
    for path in _source_files():
        rel = path.relative_to(REPO).as_posix()
        if rel in ALLOWLIST:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if pattern.search(line):
                hits.append(f"{rel}:{number}: {line.strip()[:120]}")
    assert not hits, ("Channel names belong in seed data, not code (CORE-30):\n"
                      + "\n".join(hits))


def test_allowlist_entries_explain_themselves():
    for path, reason in ALLOWLIST.items():
        assert isinstance(reason, str) and len(reason.strip()) > 10, path
