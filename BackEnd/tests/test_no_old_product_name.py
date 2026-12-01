"""CORE-65: the product is App Aftercare, and its old name doesn't creep back in.

The rename from Locol Content AI was a clean break: env vars went from LOCOL_* to
AFTERCARE_*, plugin headers from X-Locol-* to X-Aftercare-* (contract 2.0.0), and the
k8s namespace and compose service from locol-ai to aftercare. A missed LOCOL_ read
wouldn't fail loudly. It would quietly fall back to its default (MCP or plugins
switched off, say), so this fails if any of the old names reappear in code or deploy
config.

Not scanned, deliberately: docs (the upgrade note names the old names on purpose), the
plugin-contract CHANGELOG, and FrontEnd, whose internal CSS classes and JS identifiers
(`locol-item`, `locolPromptEditor`, …) are invisible to users and were left alone.
"Locol Media" is the company and stays in copyright lines.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCANNED_DIRS = ("BackEnd/src", "BackEnd/config", "Web/src", "Web/question-sets", "k8s", "bifrost/k8s",
                "deploy", "scripts", "examples")
SCANNED_FILES = ("Dockerfile", "supervisord.conf")
SOURCE_SUFFIXES = {".py", ".js", ".ts", ".html", ".css", ".json", ".yaml", ".yml", ".toml", ".sh", ".ps1",
                   ".conf", ".example", ""}
SKIP_PARTS = {"__pycache__", "node_modules", "build", "dist", ".venv"}
BANNED = re.compile(r"Locol Content AI|locol-content-ai|LOCOL_|X-Locol-|\blocol-ai\b|locol-lib|locol://")


def _files():
    for top in SCANNED_DIRS:
        for path in (REPO / top).rglob("*"):
            if path.is_file() and path.suffix in SOURCE_SUFFIXES and not SKIP_PARTS & set(path.parts):
                yield path
    for name in SCANNED_FILES:
        yield REPO / name


def test_old_product_name_is_gone_from_code_and_deploy_config():
    offenders = []
    for path in _files():
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if BANNED.search(line):
                offenders.append(f"{path.relative_to(REPO).as_posix()}:{number}: {line.strip()[:80]}")
    assert not offenders, "the old product name is back:\n" + "\n".join(offenders)
