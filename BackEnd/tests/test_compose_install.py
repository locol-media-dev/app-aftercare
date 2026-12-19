"""CORE-66, CORE-67: the Compose installer's helper and the install manifest.

scripts/compose_install.py runs inside core's image during an install. These tests run
it directly against the published fixtures (plugin-contract/install/fixtures/) and
against folders built in tmp_path. No Docker.
"""

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from plugins.contract import PLUGIN_CONTRACT_VERSION

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "plugin-contract" / "install" / "fixtures"
SCHEMA = REPO / "plugin-contract" / "install" / "install-manifest.schema.json"
COMPOSE_DIR = REPO / "deploy" / "compose"
SEP = "\x1f"


def _load_helper():
    spec = importlib.util.spec_from_file_location("compose_install", REPO / "scripts" / "compose_install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ci = _load_helper()


def _package(tmp_path, *cases):
    """A package folder whose plugins/ holds copies of the named valid fixtures."""
    for case in cases:
        shutil.copytree(FIXTURES / "valid" / case, tmp_path / "plugins" / case)
    return tmp_path


# ---- the manifest -----------------------------------------------------------

@pytest.mark.parametrize("case", sorted(p.name for p in (FIXTURES / "valid").iterdir()))
def test_valid_fixtures_are_accepted(case):
    manifest = ci.load_manifest(FIXTURES / "valid" / case)
    assert manifest["name"] == case


@pytest.mark.parametrize("case", sorted(p.name for p in (FIXTURES / "invalid").iterdir()))
def test_invalid_fixtures_are_refused_with_the_documented_message(case):
    folder = FIXTURES / "invalid" / case
    expected = (folder / "expect-error.txt").read_text(encoding="utf-8").strip()
    with pytest.raises(ci.ManifestError) as caught:
        ci.load_manifest(folder)
    assert expected in str(caught.value)


def test_schema_patterns_match_the_helpers_rules():
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    path = re.compile(schema["$defs"]["path"]["pattern"])
    for text, ok in [("compose/x.yml", True), ("/x", False), ("C:/x", False), ("../x", False),
                     ("a/../b", False), ("a/..b", True)]:
        assert bool(path.match(text)) == ok, text
    key = re.compile(schema["properties"]["questions"]["items"]["properties"]["key"]["pattern"])
    assert key.match("EXAMPLE_MODE") and not key.match("AFTERCARE_X") and not key.match("COMPOSE_FILE")
    assert schema["properties"]["install_manifest"]["const"] == ci.MANIFEST_VERSION


def test_valid_fixtures_satisfy_the_schema_where_jsonschema_is_available():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    for folder in (FIXTURES / "valid").iterdir():
        jsonschema.validate(yaml.safe_load((folder / ci.MANIFEST).read_text(encoding="utf-8")), schema)


def test_fixtures_accept_this_cores_contract():
    # If the contract's major version moves, the valid fixtures' "^2.0" must move with it.
    entry = yaml.safe_load((FIXTURES / "valid" / "example-provider" / "compose" / "plugins-config"
                            / "plugins.yaml").read_text(encoding="utf-8"))["plugins"][0]
    assert entry["contract"] == f"^{PLUGIN_CONTRACT_VERSION.split('.')[0]}.0"


# ---- discover ---------------------------------------------------------------

def test_no_plugins_folder_means_no_records(tmp_path):
    assert ci.records(ci.discover(tmp_path)) == ""


def test_discover_records_are_one_line_each_and_keep_empty_fields(tmp_path):
    root = _package(tmp_path, "example-provider", "example-minimal")
    lines = ci.records(ci.discover(root)).splitlines()
    plugins = [line.split(SEP) for line in lines if line.startswith("plugin" + SEP)]
    assert [p[1] for p in plugins] == ["example-minimal", "example-provider"]   # sorted by name
    minimal, provider = plugins
    assert minimal == ["plugin", "example-minimal", "pull",
                       "plugins/example-minimal/compose/docker-compose.example-minimal.yml", "", "",
                       "The smallest valid manifest: no questions, nothing to run afterwards."]
    assert provider[4] == "plugins/example-provider/setup/after-start.ps1"
    assert provider[5] == "plugins/example-provider/setup/after-start.sh"
    questions = [line.split(SEP) for line in lines if line.startswith("question" + SEP)]
    assert questions[0] == ["question", "example-provider", "EXAMPLE_MODE", "windows,linux,mac", "", "",
                            "fast|careful", "fast", "Which mode should it run in?"]
    # An empty default survives as an empty field (bash's read would merge tabs).
    assert questions[1][2:8] == ["EXAMPLE_FOLDER", "linux,mac", "EXAMPLE_MODE", "careful", "", ""]
    assert all(len(q) == 9 for q in questions)


def test_two_plugins_with_one_name_are_refused(tmp_path):
    _package(tmp_path, "example-provider")
    shutil.copytree(FIXTURES / "valid" / "example-provider", tmp_path / "plugins" / "copy")
    with pytest.raises(ci.ManifestError, match="two plugins are named 'example-provider'"):
        ci.discover(tmp_path)


def test_a_plugin_may_not_take_cores_service_name(tmp_path):
    folder = tmp_path / "plugins" / "aftercare"
    shutil.copytree(FIXTURES / "valid" / "example-minimal", folder)
    manifest = (folder / ci.MANIFEST).read_text(encoding="utf-8")
    (folder / ci.MANIFEST).write_text(manifest.replace("http_host: example-minimal", "http_host: aftercare"),
                                      encoding="utf-8")
    entry = folder / "compose" / "plugins-config" / "plugins.yaml"
    entry.write_text(entry.read_text(encoding="utf-8").replace("http://example-minimal:", "http://aftercare:"),
                     encoding="utf-8")
    with pytest.raises(ci.ManifestError, match="is taken"):
        ci.discover(tmp_path)


def test_folders_without_a_manifest_are_ignored(tmp_path):
    # A plugin repository checked out as plugins/ has helper folders (scanners, docs).
    _package(tmp_path, "example-minimal")
    (tmp_path / "plugins" / "docs").mkdir()
    assert [p["name"] for p in ci.discover(tmp_path)] == ["example-minimal"]


# ---- render -----------------------------------------------------------------

def test_merged_plugins_yaml_holds_each_chosen_entry_unchanged(tmp_path):
    root = _package(tmp_path, "example-provider", "example-minimal")
    text = ci.render_plugins_yaml(ci.chosen(root, "example-provider,example-minimal"))
    merged = yaml.safe_load(text)["plugins"]
    assert [e["name"] for e in merged] == ["example-minimal", "example-provider"]
    original = yaml.safe_load((FIXTURES / "valid" / "example-provider" / "compose" / "plugins-config"
                               / "plugins.yaml").read_text(encoding="utf-8"))["plugins"][0]
    assert merged[1] == original
    assert text.startswith("# Written by the installer")


def test_override_names_every_chosen_host_and_mounts_the_merged_file(tmp_path):
    root = _package(tmp_path, "example-provider", "example-minimal")
    override = yaml.safe_load(ci.render_override(ci.chosen(root, "example-provider, example-minimal")))
    core = override["services"]["aftercare"]
    assert core["environment"]["AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS"] == "example-minimal,example-provider"
    assert core["volumes"] == ["./data/plugins-config:/plugins-config:ro"]
    assert set(override) == {"services"} and set(override["services"]) == {"aftercare"}


def test_choosing_an_unknown_plugin_is_refused(tmp_path):
    root = _package(tmp_path, "example-minimal")
    with pytest.raises(ci.ManifestError, match="no plugin named nope"):
        ci.chosen(root, "nope")


def test_command_line_errors_are_one_line_on_stderr(tmp_path, capsys):
    shutil.copytree(FIXTURES / "invalid" / "contract-too-new", tmp_path / "plugins" / "x")
    assert ci.main(["discover", "--root", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: plugin 'example-provider' needs plugin contract ^9.0")
    assert captured.err.count("\n") == 1


# ---- the host scripts ---------------------------------------------------------

def test_package_files_exist():
    for name in ("install.ps1", "install.sh"):
        assert (COMPOSE_DIR / name).is_file()


def test_install_sh_has_lf_endings_and_parses():
    data = (COMPOSE_DIR / "install.sh").read_bytes()
    assert b"\r\n" not in data, "install.sh must keep LF endings (.gitattributes)"
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash isn't available")
    # A relative name from inside the folder: Git Bash on Windows reads C:\... as C:...
    assert subprocess.run([bash, "-n", "install.sh"], cwd=COMPOSE_DIR).returncode == 0


def test_the_web_ui_calls_the_api_on_the_containers_own_port():
    # CORE-74: AFTERCARE_API_URL carries the port published on the host. After a port
    # change it isn't reachable from inside the container, and every login failed.
    env = yaml.safe_load((COMPOSE_DIR / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["aftercare"]["environment"]
    assert env["AFTERCARE_API_INTERNAL_URL"] == "http://localhost:8000"
    client = (REPO / "Web" / "src" / "aftercare-lib" / "apiClient.py").read_text(encoding="utf-8")
    assert "AFTERCARE_API_URL = os.environ.get('AFTERCARE_API_INTERNAL_URL') or AFTERCARE_API_PUBLIC_URL" in client
    # What people paste into an assistant stays the public address.
    tokens = (REPO / "Web" / "src" / "aftercare-lib" / "assistantTokens.py").read_text(encoding="utf-8")
    assert "MCP_URL = f\"{AFTERCARE_API_PUBLIC_URL" in tokens


def test_two_installs_can_share_a_computer():
    # CORE-73: a fixed container_name made a second install fail to start ("name already
    # in use"). Containers are named after the folder; the installers find core's by
    # service instead of by name.
    compose = yaml.safe_load((COMPOSE_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
    for name, service in compose["services"].items():
        assert "container_name" not in service, f"{name} has a fixed container_name"
    for name in ("install.ps1", "install.sh"):
        text = (COMPOSE_DIR / name).read_text(encoding="utf-8")
        assert "docker compose ps -q aftercare" in text
        assert not re.search(r"docker inspect [^\n]*' aftercare\b", text)


def test_install_ps1_parses():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("PowerShell isn't available")
    check = ("$errors = $null; [System.Management.Automation.Language.Parser]::ParseFile("
             f"'{COMPOSE_DIR / 'install.ps1'}', [ref]$null, [ref]$errors) | Out-Null; "
             "if ($errors) { $errors | ForEach-Object { $_.Message }; exit 1 }")
    result = subprocess.run([shell, "-NoProfile", "-Command", check], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_scripts_use_the_helper_and_paths_that_exist_in_the_image():
    # The image copies scripts/ to /app/scripts and BackEnd to /app/BackEnd (Dockerfile).
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY scripts/ ./scripts/" in dockerfile and "COPY BackEnd/ ./BackEnd/" in dockerfile
    for name in ("install.ps1", "install.sh"):
        text = (COMPOSE_DIR / name).read_text(encoding="utf-8")
        assert "/app/BackEnd/.venv/bin/python" in text
        assert "/app/scripts/compose_install.py" in text
        assert "AFTERCARE_INSTALL_NONINTERACTIVE" in text and "AFTERCARE_INSTALL_REASON" in text


# ---- core stays generic -------------------------------------------------------

INSTALL_FILES = [COMPOSE_DIR / n for n in ("install.ps1", "install.sh", "docker-compose.yml", ".env.example")] \
    + [REPO / "scripts" / "compose_install.py"]


def test_installer_names_no_plugin():
    banned = re.compile(r"claude-code|CLAUDE_|app-scanner|APP_SCANNER_|\b(trivy|nuclei|zap)\b", re.IGNORECASE)
    offenders = []
    for path in INSTALL_FILES:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if banned.search(line):
                offenders.append(f"{path.relative_to(REPO).as_posix()}:{number}: {line.strip()[:80]}")
    assert not offenders, "the installer names a plugin:\n" + "\n".join(offenders)


def test_published_install_fixtures_use_generic_names_only():
    text = "".join(p.read_text(encoding="utf-8") for p in (FIXTURES.parent).rglob("*") if p.is_file())
    assert not re.search(r"claude|anthropic|scanner|trivy|nuclei|\bzap\b", text, re.IGNORECASE)
