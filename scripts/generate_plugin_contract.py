#!/usr/bin/env python3
"""Regenerate the published plugin contract (plugin-contract/) from BackEnd's code.

Usage:
    uv run --project BackEnd python scripts/generate_plugin_contract.py [--check]

Writes VERSION, schemas/, openapi.json and fixtures/ from
BackEnd/src/plugins/contract_spec.py. README.md, CHANGELOG.md, LICENSE and verify.py
are hand-written and left alone. Generated files that are no longer produced are
deleted, so a removed event cannot linger in the published spec.

--check writes nothing and exits 1 if anything would change. That is what
BackEnd/tests/test_plugin_contract_spec.py asserts too.

Run it after any change to the event catalogue, the decision format or the plugin
service API, then add a CHANGELOG.md entry and bump PLUGIN_CONTRACT_VERSION
(BackEnd/src/plugins/contract.py): minor for additions, major for changes or removals.
"""

import argparse
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(REPO_ROOT, "BackEnd")
BACKEND_SRC = os.path.join(BACKEND_DIR, "src")
CONTRACT_DIR = os.path.join(REPO_ROOT, "plugin-contract")
GENERATED_DIRS = ("schemas", "fixtures")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="Report drift without writing")
    args = parser.parse_args()

    # main.py mounts BackEnd/www relative to the working directory at import time.
    os.chdir(BACKEND_DIR)
    sys.path.insert(0, BACKEND_SRC)
    import main as backend
    from plugins.contract_spec import build_files

    files = build_files(backend.app.openapi())
    changed = []
    for relative, text in sorted(files.items()):
        path = os.path.join(CONTRACT_DIR, *relative.split("/"))
        current = open(path, encoding="utf-8").read() if os.path.exists(path) else None
        if current != text:
            changed.append(relative)
            if not args.check:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)

    stale = []
    for directory in GENERATED_DIRS:
        root = os.path.join(CONTRACT_DIR, directory)
        for dirpath, _, filenames in os.walk(root):
            for filename in filenames:
                relative = os.path.relpath(os.path.join(dirpath, filename), CONTRACT_DIR).replace(os.sep, "/")
                if relative not in files:
                    stale.append(relative)
                    if not args.check:
                        os.remove(os.path.join(dirpath, filename))

    for relative in changed:
        print(f"{'would update' if args.check else 'updated'}: plugin-contract/{relative}")
    for relative in stale:
        print(f"{'would delete' if args.check else 'deleted'}: plugin-contract/{relative}")
    if not changed and not stale:
        print("plugin-contract/ is up to date")
    if args.check and (changed or stale):
        sys.exit(1)


if __name__ == "__main__":
    main()
