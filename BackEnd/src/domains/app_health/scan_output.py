"""Scanner output, made safe to store and show (CORE-62).

A scanner's console output is the most untrusted text in the product: whatever a
third-party tool printed about the user's code or a scanned site. Core keeps it so a
non-technical user (and CORE-63's reading) can see *why* a scan did what it did, and
treats it as data at every step:

- clean(): ANSI escapes and control characters (except newline and tab) go, line endings
  become \\n, and only the last OUTPUT_LIMIT bytes are kept. An error is nearly always
  at the end, so the head is what's cut.
- mask(): the high-confidence key shapes in config/default/scan_output_masks.yaml are
  replaced by HIDDEN. A backstop only: the plugin masks first, because it knows what its
  scanner prints (docs/plugins.md §17). Core can't verify that in general.
- Web shows the result as plain text (st.code), never markdown or HTML.

The mask list is config, not code, so a new key shape is a YAML change. A pattern that
fails to compile is skipped and logged, never fatal: output is shown with the other
masks applied.
"""

import os
import re
from functools import lru_cache
from typing import List, Tuple

import yaml

OUTPUT_LIMIT = 64 * 1024            # what core stores: the last 64 KB
RAW_LIMIT = 1024 * 1024             # what a plugin may send in one call; more is a 422
HIDDEN = "‹hidden›"

MASKS_FILE_NAME = "scan_output_masks.yaml"


def _masks_file() -> str:
    # The same root the seed loaders use (AFTERCARE_CONFIG_LOCATION, default ./config).
    location = os.environ.get("AFTERCARE_CONFIG_LOCATION", "./config")
    return os.path.join(location, "default", MASKS_FILE_NAME)

# CSI sequences (colours, cursor moves), OSC sequences (titles, links), and lone escapes.
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


@lru_cache(maxsize=1)
def _masks() -> Tuple[Tuple[str, "re.Pattern"], ...]:
    try:
        with open(_masks_file(), encoding="utf-8") as fh:
            entries = (yaml.safe_load(fh) or {}).get("masks") or []
    except (OSError, yaml.YAMLError) as e:
        print(f"[SCANS] output masks not loaded ({type(e).__name__}); storing output unmasked by core")
        return ()
    compiled = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("pattern"), str):
            continue
        try:
            compiled.append((str(entry.get("name", "?")), re.compile(entry["pattern"])))
        except re.error:
            print(f"[SCANS] output mask {entry.get('name', '?')!r} doesn't compile; skipped")
    return tuple(compiled)


def reload_masks() -> None:
    """Forget the cached mask list (tests, or after the YAML changes)."""
    _masks.cache_clear()


def mask_names() -> List[str]:
    return [name for name, _ in _masks()]


def _hide(match: "re.Match") -> str:
    keep = match.groupdict().get("keep")
    return f"{keep}{HIDDEN}" if keep else HIDDEN


def mask(text: str) -> str:
    """Hide every configured key shape in `text`."""
    for _name, pattern in _masks():
        text = pattern.sub(_hide, text)
    return text


def clean(raw) -> Tuple[str, bool]:
    """(text to store, whether it was cut). Non-text gives ("", False)."""
    if not isinstance(raw, str) or not raw:
        return "", False
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = _ANSI.sub("", text)
    text = _CONTROL.sub("", text)  # \t (0x09) and \n (0x0a) survive: they're outside the class
    text = mask(text)
    data = text.encode("utf-8")
    if len(data) <= OUTPUT_LIMIT:
        return text, False
    tail = data[-OUTPUT_LIMIT:].decode("utf-8", "ignore")
    # Start on a whole line, so the first thing shown isn't half a line.
    newline = tail.find("\n")
    if 0 <= newline < 2048:
        tail = tail[newline + 1:]
    return tail, True
