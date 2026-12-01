"""CORE-57: core names no real scanner.

Scanners are plugins. What a scanner is called, what it checks and how it's set up come
from the plugin's scanner.catalogue answer, so core works the same for any scanner and
stays free of plugin-specific names (CLAUDE.md §4.13). This fails if one creeps into
BackEnd, Web or FrontEnd source, or into the question sets.

Not scanned, deliberately: docs, tests and the user stories, which discuss real
scanners by name.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCANNED_DIRS = ("BackEnd/src", "Web/src", "Web/question-sets", "FrontEnd/src")
SOURCE_SUFFIXES = {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".json", ".yaml", ".yml"}
SKIP_PARTS = {"__pycache__", "node_modules", "build", "dist"}
BANNED = re.compile(r"\b(trivy|nuclei|zaproxy|zap)\b", re.IGNORECASE)


def test_no_scanner_is_named_in_core():
    offenders = []
    for top in SCANNED_DIRS:
        for path in (REPO / top).rglob("*"):
            if not path.is_file() or path.suffix not in SOURCE_SUFFIXES or SKIP_PARTS & set(path.parts):
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if BANNED.search(line):
                    offenders.append(f"{path.relative_to(REPO).as_posix()}:{number}: {line.strip()[:80]}")
    assert not offenders, "core names a scanner:\n" + "\n".join(offenders)
