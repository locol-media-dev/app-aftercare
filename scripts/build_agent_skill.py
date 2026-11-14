#!/usr/bin/env python3
"""Regenerate the Locol Content AI Agent Skill from the MCP workflows (CORE-42).

Usage:
    uv run --project BackEnd python scripts/build_agent_skill.py [--check]

Writes examples/agent-skill/locol-content-ai/SKILL.md and reference.md from
BackEnd/src/mcp_server/workflows/*.md (the same text the MCP server offers as prompts)
and from the server's tool catalogue. Generated and committed, like the help page, so
the image build needs nothing extra; tests/test_mcp_workflows.py fails when the
committed copy is stale. --check exits 1 instead of writing.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "examples", "agent-skill", "locol-content-ai")


def build() -> dict:
    sys.path.insert(0, os.path.join(ROOT, "BackEnd", "src"))
    from mcp_server import runtime
    runtime.load_handlers()
    from mcp_server.workflows import render_skill_bundle
    return render_skill_bundle()


def main(argv) -> int:
    check = "--check" in argv
    stale = []
    for name, text in build().items():
        path = os.path.join(OUT_DIR, name)
        current = open(path, encoding="utf-8").read() if os.path.exists(path) else None
        if current == text:
            continue
        stale.append(name)
        if not check:
            os.makedirs(OUT_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            print(f"updated: {os.path.relpath(path, ROOT)}")
    if check and stale:
        print("stale: " + ", ".join(stale) + " (run scripts/build_agent_skill.py)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
