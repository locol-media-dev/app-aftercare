# Locol Content AI Agent Skill

An [Agent Skill](https://docs.claude.com/en/docs/agents-and-tools/agent-skills) that
teaches an AI assistant how to use Locol Content AI through its MCP interface
([docs/mcp.md](../../docs/mcp.md)): the order of the stages, when to stop and ask, and
the rules every step follows (nothing is posted, the user's own words, ask before
replacing).

```
locol-content-ai/
├── SKILL.md       the skills: catch me up, find my voice, tell my business story, …
└── reference.md   every MCP tool, with the access it needs
```

**Using it.** Download it from the web app's **🔌 Connect an AI assistant** page, or
copy `locol-content-ai/` from here. Add it to your assistant as a skill, and connect the
Locol MCP server as that page explains. The skill does nothing without the connection.

**Don't edit these files by hand.** They're generated from the same text the MCP server
offers as prompts (`BackEnd/src/mcp_server/workflows/*.md`) and from its tool catalogue:

```
uv run --project BackEnd python scripts/build_agent_skill.py
```

A test fails if the committed copy is stale.

**Licence.** Apache-2.0 ([LICENSE](./LICENSE), [NOTICE](./NOTICE)), unlike the rest of
the repository, so people and organisations can adapt it freely.
