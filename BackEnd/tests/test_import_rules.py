"""The 04a §3 import rules, as warnings only for now (step 2: "non-blocking").

As modules move into domains (steps 3-9) the list below shrinks. When it is empty the
check becomes a failure. It never fails today: it reports, so the trend is visible in
every test run.

Rules checked:
- sqlite3 and get_db_connection are imported only by repository.py files, platform/db
  (aftercare_platform/db) and the two legacy database modules (db_manager, shared_db).
- aftercare_platform imports nothing outside aftercare_platform (and the stdlib/libs).
"""
import ast
import sys
import warnings
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
DB_ALLOWED = {"db_manager.py", "shared_db.py"}


def _modules():
    for path in SRC.rglob("*.py"):
        if "__pycache__" not in path.parts:
            yield path.relative_to(SRC).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name, None
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                yield node.module, a.name


def _db_allowed(rel):
    return (rel in DB_ALLOWED or rel.endswith("/repository.py") or rel == "repository.py"
            or rel.startswith("aftercare_platform/db/"))


def database_violations():
    out = []
    for rel, tree in _modules():
        if _db_allowed(rel):
            continue
        for module, name in _imports(tree):
            if module == "sqlite3" or name == "get_db_connection":
                out.append(f"{rel}: {name or module}")
    return sorted(set(out))


def platform_violations():
    local = {p.stem for p in SRC.glob("*.py")} | {p.name for p in SRC.iterdir() if p.is_dir()}
    out = []
    for rel, tree in _modules():
        if not rel.startswith("aftercare_platform/"):
            continue
        for module, _ in _imports(tree):
            top = module.split(".")[0]
            if top in local and top != "aftercare_platform":
                out.append(f"{rel}: imports {module}")
    return sorted(set(out))


def test_import_rules_report():
    db = database_violations()
    plat = platform_violations()
    if db or plat:
        warnings.warn(
            f"04a §3 import rules: {len(db)} database import(s) outside repositories, "
            f"{len(plat)} platform import(s) of app modules (non-blocking until step 9)",
            stacklevel=1,
        )
        print("\n".join(["import-lint:"] + db + plat), file=sys.stderr)


def test_the_check_sees_a_violation():
    """Guard against a check that silently finds nothing."""
    tree = ast.parse("import sqlite3\nfrom db_manager import get_db_connection\n")
    found = [(m, n) for m, n in _imports(tree) if m == "sqlite3" or n == "get_db_connection"]
    assert len(found) == 2
