#!/usr/bin/env python3
"""The installer's helper: reads plugin install manifests and writes the merged files (CORE-66, CORE-67).

deploy/compose/install.ps1 and install.sh do the host's side of an install: they check
Docker, ask questions, edit .env and run Compose. Neither PowerShell 5.1 nor bash can
read YAML, and core's image already can, so the parsing lives here and runs inside the
image the package pins. Its version always matches the package's.

    docker run --rm --entrypoint /app/BackEnd/.venv/bin/python -v "<folder>:/install:ro" \
        <image> /app/scripts/compose_install.py <command> --root /install [...]

Commands:
    discover                         every plugin and question, one record per line
    render-plugins-yaml --plugins a,b   the merged plugins.yaml core reads
    render-override --plugins a,b       data/docker-compose.plugins.yml

It's pure: it reads the folder (mounted read-only) and writes only to stdout. The host
script writes the files, so on Linux they belong to the person who ran the installer,
not to whatever user the image runs as. Errors go to stderr, one plain sentence each,
and the exit code is 2.

Records are separated by newlines and fields by the ASCII unit separator (0x1F), not
tabs: bash's `read` merges consecutive tabs, which would lose an empty default.

It names no plugin. It finds them by file name: plugins/<folder>/aftercare-install.yaml.
"""

import argparse
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

# Core's own contract version and range check, from the source tree in a clone or from
# /app/BackEnd/src in the image. Same relative path in both.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "BackEnd" / "src"))
from plugins.contract import PLUGIN_CONTRACT_VERSION, satisfies  # noqa: E402

MANIFEST = "aftercare-install.yaml"
MANIFEST_VERSION = 1
SEP = "\x1f"

_NAME = re.compile(r"^[a-z0-9-]{1,63}$")        # registry.py's rule for plugin names
_KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")
_RESERVED_PREFIXES = ("AFTERCARE_", "COMPOSE_")  # core's settings and Compose's own
_PLATFORMS = ("windows", "linux", "mac")
_TOP_KEYS = {"install_manifest", "name", "summary", "compose_override", "plugins_yaml_entry",
             "http_host", "build", "questions", "after_start"}
_REQUIRED = ("install_manifest", "name", "summary", "compose_override", "plugins_yaml_entry",
             "http_host", "build")
_QUESTION_KEYS = {"key", "prompt", "default", "choices", "platforms", "when"}


class ManifestError(Exception):
    """One plain sentence, naming the plugin, for the person running the installer."""


def _text(value, what: str, label: str, allow_empty: bool = False) -> str:
    """A one-line string that survives the record format and a terminal."""
    if value is None and allow_empty:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ManifestError(f"{label}: {what} must be text")
    value = str(value)
    if not value.strip() and not allow_empty:
        raise ManifestError(f"{label}: {what} is empty")
    if any(ch in value for ch in ("\n", "\r", "\t", SEP)):
        raise ManifestError(f"{label}: {what} must be one line")
    return value


def _relative_file(folder: Path, value, what: str, label: str) -> str:
    """A path inside the plugin's own folder, with forward slashes."""
    text = _text(value, what, label)
    if text.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", text) or ".." in re.split(r"[\\/]", text):
        raise ManifestError(f"{label}: {what} must be a path inside the plugin's folder")
    path = folder / text
    if not path.is_file():
        raise ManifestError(f"{label}: {what} {text!r} doesn't exist")
    return text.replace("\\", "/")


def _questions(raw, label: str) -> list:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ManifestError(f"{label}: questions must be a list")
    seen, out = [], []
    for index, item in enumerate(raw):
        where = f"{label}: questions[{index}]"
        if not isinstance(item, dict):
            raise ManifestError(f"{where} must be a mapping")
        unknown = set(item) - _QUESTION_KEYS
        if unknown:
            raise ManifestError(f"{where}: unknown keys {sorted(unknown)}")
        key = _text(item.get("key"), "key", where)
        if not _KEY.match(key):
            raise ManifestError(f"{where}: key {key!r} must be capitals, digits and _")
        if key.startswith(_RESERVED_PREFIXES):
            raise ManifestError(f"{where}: key {key!r} uses a name core or Compose reserves")
        if key in seen:
            raise ManifestError(f"{where}: key {key!r} is asked twice")
        prompt = _text(item.get("prompt"), "prompt", where)
        default = _text(item.get("default", ""), "default", where, allow_empty=True)
        choices = item.get("choices") or []
        if not isinstance(choices, list):
            raise ManifestError(f"{where}: choices must be a list")
        choices = [_text(c, "a choice", where) for c in choices]
        if any("|" in c for c in choices):
            raise ManifestError(f"{where}: a choice can't contain |")
        if choices and default and default not in choices:
            raise ManifestError(f"{where}: the default isn't one of the choices")
        platforms = item.get("platforms") or list(_PLATFORMS)
        if not isinstance(platforms, list) or not platforms or any(p not in _PLATFORMS for p in platforms):
            raise ManifestError(f"{where}: platforms must be a list of {', '.join(_PLATFORMS)}")
        when = item.get("when")
        when_key = when_value = ""
        if when is not None:
            if not isinstance(when, dict) or set(when) != {"key", "equals"}:
                raise ManifestError(f"{where}: when must be {{key: ..., equals: ...}}")
            when_key = _text(when["key"], "when.key", where)
            when_value = _text(when["equals"], "when.equals", where, allow_empty=True)
            if when_key not in seen:
                raise ManifestError(f"{where}: when names {when_key!r}, which isn't asked earlier")
        seen.append(key)
        out.append({"key": key, "prompt": prompt, "default": default, "choices": choices,
                    "platforms": platforms, "when_key": when_key, "when_value": when_value})
    return out


def _entry(folder: Path, rel: str, name: str, http_host: str, label: str) -> dict:
    """The plugin's single plugins.yaml entry, checked against the manifest and this core."""
    try:
        data = yaml.safe_load((folder / rel).read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ManifestError(f"{label}: {rel} isn't valid YAML ({exc.__class__.__name__})") from None
    entries = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        raise ManifestError(f"{label}: {rel} must hold exactly one entry under plugins:")
    entry = entries[0]
    if entry.get("name") != name:
        raise ManifestError(f"{label}: the entry in {rel} is named {entry.get('name')!r}, not {name!r}")
    host = urlsplit(str(entry.get("url", ""))).hostname
    if host != http_host:
        raise ManifestError(f"{label}: http_host is {http_host!r} but the entry's url points at {host!r}")
    spec = str(entry.get("contract", ""))
    try:
        compatible = satisfies(PLUGIN_CONTRACT_VERSION, spec)
    except ValueError:
        raise ManifestError(f"{label}: contract {spec!r} in {rel} can't be read") from None
    if not compatible:
        raise ManifestError(f"{label} needs plugin contract {spec}, and this App Aftercare "
                            f"release has {PLUGIN_CONTRACT_VERSION}. Use a matching release "
                            f"of the plugin or of App Aftercare.")
    return entry


def load_manifest(folder: Path) -> dict:
    """Read and check plugins/<folder>/aftercare-install.yaml. Raises ManifestError."""
    label = f"plugin folder {folder.name!r}"
    try:
        raw = yaml.safe_load((folder / MANIFEST).read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ManifestError(f"{label}: {MANIFEST} isn't valid YAML ({exc.__class__.__name__})") from None
    if not isinstance(raw, dict):
        raise ManifestError(f"{label}: {MANIFEST} must be a mapping")
    unknown = set(raw) - _TOP_KEYS
    if unknown:
        raise ManifestError(f"{label}: unknown keys {sorted(unknown)} in {MANIFEST}")
    missing = [k for k in _REQUIRED if k not in raw]
    if missing:
        raise ManifestError(f"{label}: {MANIFEST} is missing {', '.join(missing)}")
    if raw["install_manifest"] != MANIFEST_VERSION:
        raise ManifestError(f"{label}: install_manifest {raw['install_manifest']!r} is newer than "
                            f"this installer understands ({MANIFEST_VERSION})")
    name = _text(raw["name"], "name", label)
    if not _NAME.match(name):
        raise ManifestError(f"{label}: name must be lower-case letters, digits and -")
    label = f"plugin {name!r}"
    http_host = _text(raw["http_host"], "http_host", label)
    if not _NAME.match(http_host):
        raise ManifestError(f"{label}: http_host must be a Compose service name")
    if raw["build"] not in ("local", "pull"):
        raise ManifestError(f"{label}: build must be local or pull")
    after = raw.get("after_start")
    after_ps1 = after_sh = ""
    if after is not None:
        if not isinstance(after, dict) or set(after) != {"ps1", "sh"}:
            raise ManifestError(f"{label}: after_start needs both ps1 and sh, and nothing else")
        after_ps1 = _relative_file(folder, after["ps1"], "after_start.ps1", label)
        after_sh = _relative_file(folder, after["sh"], "after_start.sh", label)
    entry_rel = _relative_file(folder, raw["plugins_yaml_entry"], "plugins_yaml_entry", label)
    return {
        "folder": folder.name,
        "name": name,
        "summary": _text(raw["summary"], "summary", label),
        "compose_override": _relative_file(folder, raw["compose_override"], "compose_override", label),
        "entry": _entry(folder, entry_rel, name, http_host, label),
        "entry_rel": entry_rel,
        "http_host": http_host,
        "build": raw["build"],
        "questions": _questions(raw.get("questions"), label),
        "after_ps1": after_ps1,
        "after_sh": after_sh,
    }


def discover(root: Path) -> list:
    """Every plugin in root/plugins, sorted by name. Raises ManifestError on the first problem."""
    plugins_dir = root / "plugins"
    if not plugins_dir.is_dir():
        return []
    found = [load_manifest(d) for d in sorted(plugins_dir.iterdir())
             if d.is_dir() and (d / MANIFEST).is_file()]
    names, hosts = set(), set()
    for plugin in found:
        if plugin["name"] in names:
            raise ManifestError(f"two plugins are named {plugin['name']!r}")
        if plugin["http_host"] in hosts or plugin["http_host"] == "aftercare":
            raise ManifestError(f"plugin {plugin['name']!r}: service name {plugin['http_host']!r} is taken")
        names.add(plugin["name"])
        hosts.add(plugin["http_host"])
    return sorted(found, key=lambda p: p["name"])


def chosen(root: Path, names: str) -> list:
    wanted = [n.strip() for n in (names or "").split(",") if n.strip()]
    by_name = {p["name"]: p for p in discover(root)}
    unknown = [n for n in wanted if n not in by_name]
    if unknown:
        raise ManifestError(f"no plugin named {', '.join(unknown)} in plugins/")
    return [by_name[n] for n in sorted(set(wanted))]


def records(plugins: list) -> str:
    lines = []
    for p in plugins:
        override = f"plugins/{p['folder']}/{p['compose_override']}"
        ps1 = f"plugins/{p['folder']}/{p['after_ps1']}" if p["after_ps1"] else ""
        sh = f"plugins/{p['folder']}/{p['after_sh']}" if p["after_sh"] else ""
        lines.append(SEP.join(["plugin", p["name"], p["build"], override, ps1, sh, p["summary"]]))
        for q in p["questions"]:
            lines.append(SEP.join(["question", p["name"], q["key"], ",".join(q["platforms"]),
                                   q["when_key"], q["when_value"], "|".join(q["choices"]),
                                   q["default"], q["prompt"]]))
    return "".join(line + "\n" for line in lines)


def render_plugins_yaml(plugins: list) -> str:
    header = ("# Written by the installer from each plugin's own entry:\n"
              + "".join(f"#   plugins/{p['folder']}/{p['entry_rel']}\n" for p in plugins)
              + "# Core reads exactly one plugins.yaml (docs/plugins.md §16). Don't edit it here:\n"
              + "# the next install run writes it again.\n")
    body = yaml.safe_dump({"plugins": [p["entry"] for p in plugins]}, sort_keys=False,
                          default_flow_style=False, allow_unicode=True)
    return header + body


def render_override(plugins: list) -> str:
    hosts = ",".join(p["http_host"] for p in plugins)
    return ("# Written by the installer. Last in COMPOSE_FILE, so it replaces each plugin's own\n"
            "# single-entry plugins.yaml mount and host list with the merged ones. Don't edit:\n"
            "# the next install run writes it again.\n"
            "services:\n"
            "  aftercare:\n"
            "    environment:\n"
            f"      AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS: \"{hosts}\"\n"
            "    volumes:\n"
            "      - ./data/plugins-config:/plugins-config:ro\n")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("discover", "render-plugins-yaml", "render-override"))
    parser.add_argument("--root", default=os.getcwd(), help="the package folder")
    parser.add_argument("--plugins", default="", help="comma-separated plugin names")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        if args.command == "discover":
            text = records(discover(root))
        else:
            plugins = chosen(root, args.plugins)
            if not plugins:
                raise ManifestError("no plugins chosen")
            text = render_plugins_yaml(plugins) if args.command == "render-plugins-yaml" else render_override(plugins)
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
