"""The 04a §3 import rules. Blocking since step 9: a violation fails the suite.

Steps 2-8 ran this as a warning while modules moved into domains; the list reached
zero in step 9.

Rules checked:
- sqlite3 and get_db_connection are imported only by repository.py files, platform/db
  (aftercare_platform/db) and the two legacy database modules (db_manager, shared_db).
- aftercare_platform imports nothing outside aftercare_platform (and the stdlib/libs).
"""
import ast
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


def test_import_rules_hold():
    db = database_violations()
    plat = platform_violations()
    assert not db, "sqlite3 / get_db_connection outside repositories (04a §3):\n" + "\n".join(db)
    assert not plat, "aftercare_platform imports app modules (04a §3):\n" + "\n".join(plat)


def test_the_check_sees_a_violation():
    """Guard against a check that silently finds nothing."""
    tree = ast.parse("import sqlite3\nfrom db_manager import get_db_connection\n")
    found = [(m, n) for m, n in _imports(tree) if m == "sqlite3" or n == "get_db_connection"]
    assert len(found) == 2
