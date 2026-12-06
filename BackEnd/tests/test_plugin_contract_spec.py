"""The published plugin contract (CORE-12) matches the code, and its fixtures mean what they say."""

import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import main
from plugins import contract, hooks
from plugins.contract_spec import build_files
from plugins.signing import verify

CONTRACT_DIR = Path(__file__).resolve().parents[2] / "plugin-contract"
REGENERATE = "uv run --project BackEnd python scripts/generate_plugin_contract.py"


@pytest.fixture(scope="module")
def generated():
    return build_files(main.app.openapi())


def _fixtures(sub):
    return sorted((CONTRACT_DIR / "fixtures" / sub).glob("*.json"))


def _load_reference_verifier():
    """plugin-contract/verify.py: the Apache-2.0 snippet plugin authors copy."""
    spec = importlib.util.spec_from_file_location("contract_verify", CONTRACT_DIR / "verify.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_checked_in_contract_matches_the_code(generated):
    drift = []
    for relative, text in generated.items():
        path = CONTRACT_DIR / relative
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            drift.append(relative)
    assert not drift, f"plugin-contract/ is out of date for {drift}. Run: {REGENERATE}"


def test_no_stale_generated_files(generated):
    on_disk = {
        str(p.relative_to(CONTRACT_DIR)).replace(os.sep, "/")
        for d in ("schemas", "fixtures") for p in (CONTRACT_DIR / d).rglob("*") if p.is_file()
    }
    assert on_disk <= set(generated), f"Stale files: {on_disk - set(generated)}. Run: {REGENERATE}"


def test_version_file_matches_core():
    assert (CONTRACT_DIR / "VERSION").read_text().strip() == contract.PLUGIN_CONTRACT_VERSION


@pytest.mark.parametrize("path", _fixtures("deliveries"), ids=lambda p: p.name)
def test_delivery_fixtures_verify_as_documented(path):
    fixture = json.loads(path.read_text(encoding="utf-8"))
    secret, body, headers = fixture["signing_secret"].encode(), fixture["body"].encode(), fixture["headers"]
    expect = fixture["expect"]

    # Core's own verifier and the published reference snippet must agree.
    ours = verify(secret, headers["X-Aftercare-Timestamp"], headers["X-Aftercare-Signature"], body, now=fixture["verify_at"])
    reference = _load_reference_verifier()
    theirs = reference.verify_signature(secret, headers["X-Aftercare-Timestamp"], headers["X-Aftercare-Signature"],
                                        body, now=fixture["verify_at"])
    assert ours == theirs == expect["signature_valid"]
    assert reference.contract_compatible(headers["X-Aftercare-Contract-Version"]) == expect["contract_compatible"]
    assert fixture["signing_secret"] == contract.TEST_ONLY_SIGNING_SECRET


def _owner():
    return SimpleNamespace(name="example-plugin", owns_holds=frozenset({"example_hold"}))


@pytest.mark.parametrize("path", _fixtures("decisions/accepted"), ids=lambda p: p.name)
def test_accepted_decisions_parse(path):
    assert hooks._parse_answer(path.read_bytes(), _owner()) is not None


@pytest.mark.parametrize("path", _fixtures("decisions/rejected"), ids=lambda p: p.name)
def test_rejected_decisions_are_failures(path):
    assert hooks._parse_answer(path.read_bytes(), _owner()) is None


def test_redeemable_hold_fixture_keeps_its_fields():
    answer = hooks._parse_answer(
        (CONTRACT_DIR / "fixtures/decisions/accepted/allow-with-redeemable-hold.json").read_bytes(), _owner())
    [hold] = answer.holds
    assert hold.redeemable is True and hold.redeem_ttl_hours == 48


def test_openapi_publishes_only_the_plugin_service_api():
    published = json.loads((CONTRACT_DIR / "openapi.json").read_text(encoding="utf-8"))
    assert published["paths"]
    assert all(p.startswith("/api/plugin/v1/") for p in published["paths"])
    assert published["info"]["version"] == contract.PLUGIN_CONTRACT_VERSION


def test_contract_directory_is_permissively_licensed():
    assert "Apache License" in (CONTRACT_DIR / "LICENSE").read_text(encoding="utf-8")
    assert "Apache" in (CONTRACT_DIR / "NOTICE").read_text(encoding="utf-8")


def test_public_contract_names_no_real_plugin():
    # Core stays plugin-agnostic: the published examples use generic names only.
    text = "".join(p.read_text(encoding="utf-8") for p in CONTRACT_DIR.rglob("*") if p.is_file() and p.suffix in (".json", ".md"))
    for specific in ("waitlist-plugin", "password-strength", "email-verification"):
        assert specific not in text


ECHO_DIR = CONTRACT_DIR.parent / "examples" / "plugins" / "echo"


def test_echo_plugin_vendors_the_reference_verifier_verbatim():
    assert (ECHO_DIR / "verify.py").read_text(encoding="utf-8") == (CONTRACT_DIR / "verify.py").read_text(encoding="utf-8")


def test_echo_plugin_imports_nothing_from_core():
    import ast

    core_modules = {p.stem for p in (Path(main.__file__).parent).glob("*.py")} | {"plugins"}
    for path in ECHO_DIR.rglob("*.py"):
        # Only the plugin's own code is under test. A local virtualenv (from running the
        # echo plugin with uv) holds third-party packages, and one importing a module
        # that happens to be called `main` would otherwise fail this as a core import.
        if any(part.startswith(".") or part in ("venv", "__pycache__")
               for part in path.relative_to(ECHO_DIR).parts[:-1]):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = {
            (node.module or "").split(".")[0] if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0]
            for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in (node.names if isinstance(node, ast.Import) else [None])
        }
        assert not (imported & (core_modules - {"verify", "app"})), (path, imported & core_modules)


# ---- app scanners (contract 1.4) -------------------------------------------------

def _scanner_model(name):
    from plugins.contract_spec import ScannerCatalogueAnswer, ScannerFoldersAnswer, ScanRequestedAnswer
    if name.startswith("folders"):
        return ScannerFoldersAnswer
    return ScannerCatalogueAnswer if name.startswith("catalogue") else ScanRequestedAnswer


@pytest.mark.parametrize("path", _fixtures("scanner/accepted"), ids=lambda p: p.name)
def test_accepted_scanner_answers_parse(path):
    from plugins import app_scanner
    body = json.loads(path.read_text(encoding="utf-8"))
    _scanner_model(path.name).model_validate(body)
    if path.name.startswith("catalogue"):
        # Core's own lenient parser keeps every scanner a published-valid answer lists.
        parsed = [app_scanner._parse_scanner("example-plugin", s) for s in body["scanners"]]
        assert all(parsed) and len(parsed) == len(body["scanners"])
    if path.name.startswith("folders"):
        # ...and every folder a published-valid scanner.folders answer lists (CORE-70).
        assert len(app_scanner._parse_folders(body)["folders"]) == len(body["folders"])


@pytest.mark.parametrize("path", _fixtures("scanner/rejected"), ids=lambda p: p.name)
def test_rejected_scanner_answers_fail_the_published_shape(path):
    from pydantic import ValidationError
    body = json.loads(path.read_text(encoding="utf-8"))
    with pytest.raises(ValidationError):
        _scanner_model(path.name).model_validate(body)
