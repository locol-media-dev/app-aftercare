# App Aftercare

---

![Your app deserves a life after launch. App Aftercare looks after what comes next for the app you vibecoded: security checks on its code and running site, with results in plain English ready to paste into your AI agent; post ideas that get it in front of its people; drafts that sound like you. Coming next: slop control and token cost tracking.](./cover.png)

---

**App Aftercare for vibecoders.** You vibecoded something real. App Aftercare is the
open-source harness that looks after what comes next — keeping your app secure and getting
it in front of the people it was built for — so you can get back to building.

## Overview

It looks after two things today:

- **Security — lock it down before someone else finds the door.** In **🧩 My Apps** you
  describe an app once (where its code is, where it runs), then turn on checks that look
  at its code and its running site, on demand or on a schedule. Each run ends with a
  plain-English **What happened** report: what's new, what's still there and what's gone
  since the last run, ready to paste into your AI agent to fix. The checks come from
  scanner plugins; an installation without one has no My Apps page
  ([docs/how-to-use.md §10](./docs/how-to-use.md#10-my-apps-when-your-installation-has-scanners)).
- **Socialize and distribute — get your app in front of its people**, on the channels
  you already use, without becoming a full-time marketer. That's the storytelling
  workflow below.

Coming next: **slop control** for AI-written code, and **token cost tracking** so you can
see where your AI spend goes. Neither is in this release.

### Telling your app's story

Online communities are unforgiving toward marketing and generous toward people. A
promotional post gets ignored or downvoted into silence; a genuinely useful one — someone sharing what they
learned the hard way — earns replies, questions, and trust. The difference is not
tone or polish. It is whether the post gives a community something it did not have
before.

App Aftercare is built around that constraint. It does not help you advertise;
it helps you work out which parts of your experience are worth a community's
attention, and then tell them as a series of posts that earn their place. The value
you offer comes first, and your business follows from it.

To do that it manages the whole cycle in one place:

1. **Find what you know.** A survey draws out your business, your professional
   expertise, and — just as importantly — your hobbies and interests. Hard-won
   knowledge and genuine enthusiasm are what a community responds to; a product
   description is not.
2. **Find the stories in it.** The AI reads that material back and proposes personal
   stories worth telling, each framed as a narrative rather than a pitch, with a
   reason the audience should care and suggested channels and communities where it
   would land.
3. **Break a story into a series.** A chosen story becomes a project with its own
   survey to sharpen the angle, then a set of individual posts — the first
   introducing the series, the rest developing it — each with its own purpose,
   channel and post format, and the business goal it quietly serves. Reddit, LinkedIn,
   Facebook, X, a blog and a newsletter ship ready to use, each with its own writing
   guidance and templates, and you can add your own.
4. **Write it in your voice.** Drafts are generated per post from configurable prompt
   templates, optionally steered by a saved writing-style profile you pick per project,
   then finished by hand in a built-in rich-text editor with the AI on call for
   re-writes.

Along the way you can star the post ideas you're working on, and the
**🔥 Hot List** brings you back to them, along with the ones you drafted last. You can also do all of this in
conversation from an AI assistant such as Claude: App Aftercare has an
[MCP](https://modelcontextprotocol.io/) interface, which you connect from
**🔌 Connect an AI assistant** with a token you can revoke ([docs/mcp.md](./docs/mcp.md)).
An assistant only ever works on the one account that connected it.

Everything you produce stays yours: each account gets its own database, and nothing
is posted anywhere. The tool takes you as far as a finished draft — publishing, and
the judgment about which community it genuinely belongs in, remain with you.

For a click-by-click walkthrough of the whole cycle, see
[docs/how-to-use.md](./docs/how-to-use.md).

## Install

The standard install is **Docker Compose** on your own machine, from a release download.
You need [Docker Desktop](https://docs.docker.com/desktop/) (or Docker Engine with the
Compose plugin on Linux) and a few GB of disk — no clone, no Python. Every image is
built by GitHub and pulled; nothing is compiled on your computer unless you choose a
plugin that must be.

Pick one download. Both are small archives (a compose file, an installer, licences) that
pin the images of that release:

| Download | From | What you get |
|---|---|---|
| **`app-aftercare-<version>-plugins-<version>.zip`** — recommended | [the plugins' releases](https://github.com/locol-media/app-aftercare-plugins-open-source/releases/latest) | App Aftercare **with the security checks** (🧩 My Apps), and the optional Claude Code plugin |
| `app-aftercare-<version>.zip` | [core's releases](https://github.com/locol-media/app-aftercare/releases/latest) | App Aftercare alone: the storytelling workflow, no My Apps |

Take the `.zip` on Windows or macOS, the `.tar.gz` on Linux — the package, not "Source
code" — and extract it.

1. In the extracted folder, run the installer:

   - Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File install.ps1`
   - Linux, Mac: `bash install.sh`

   It checks Docker and asks a few questions (each with a default). With the plugins
   download it then offers each plugin; **Install it?** defaults to yes. The security
   checks start scans in containers on your computer, which it says before asking. Their
   image is pulled; Claude Code's, if you choose it, is built on your computer (a few
   minutes the first time), because it downloads Claude Code from Anthropic. Then it
   starts everything and waits until it's ready. The first start creates its own keys
   and database in `./data`. Running it again is a safe refresh. For core alone you can
   skip it and run `docker compose up -d`.
2. Open **<http://localhost:8501>** and register an account.
3. Pick your model in **⚙️ Config Manager → 🤖 LLMs**. A new account comes with example
   rows for OpenAI, Anthropic Claude, Google Gemini, and Ollama or LM Studio on your own
   computer: open one, fill in **API Key** (local models need none), **💾 Update**, then
   **✅ Use for generation**. The key is encrypted at rest. With an LLM-provider plugin
   installed and signed in (such as the open-source Claude Code plugin), that plugin is
   your default and you need no key at all.
4. **Back up `data/keys/db_encryption.key`** before you store anything real — it is the
   only copy of the key that decrypts every stored API key.

The `README.md` inside the package covers everyday commands, reaching the app from
another machine, upgrading and troubleshooting; the full guide is
[docs/deploy-compose.md](./docs/deploy-compose.md). Then
[docs/how-to-use.md](./docs/how-to-use.md) walks through the app itself.

Working on the code instead? See [Development](#development) below.

## How it's put together

Three components share one backend, and AI assistants can use it too:

- **[BackEnd](./BackEnd)** — a FastAPI service that owns accounts, per-user data (SQLite, one database per user), LLM configuration, and content-generation/brainstorming logic. Both UI surfaces below talk to it as their API.
- **[Web](./Web)** — a Streamlit app that's the main entry point: login/registration, a business survey, campaign brainstorming, 🧩 My Apps and its security checks (when a scanner plugin is installed), and configuration (which LLMs/channels/prompts are available).
- **[FrontEnd](./FrontEnd)** — the source project for the Content Editor, a rich-text authoring UI (built on [Quill](https://quilljs.com/) via a customized fork of [stencil-quill](https://github.com/KillerCodeMonkey/stencil-quill)). It's built as static assets served directly by `BackEnd`, not run as its own service.
- **MCP interface** — `BackEnd` also serves `/api/mcp`, where an AI assistant uses a scoped assistant token (or OAuth sign-in) to read and work on its user's surveys, campaigns, ideas, drafts and voices. Off unless `AFTERCARE_MCP_ENABLED` is set; Docker Compose turns it on. See [docs/mcp.md](./docs/mcp.md).

```
Web (Streamlit, :8501*) ───┐
FrontEnd (built into /www) ┼──▶ BackEnd (FastAPI, :8000*) ──▶ SQLite (per user) + LLM providers
AI assistant (/api/mcp) ───┘        (OpenAI / Gemini / Claude / local)
```

<sub>* Default ports — both are configurable via `AFTERCARE_WEB_PORT` / `AFTERCARE_BACKEND_PORT`; see [docs/deploy-local.md](./docs/deploy-local.md#9-configuration-reference).</sub>

**Plugins** are separate HTTP services that talk to the app only through a published, versioned contract ([plugin-contract/](./plugin-contract/)). They're off unless `AFTERCARE_PLUGINS_ENABLED` is set, and core runs exactly as before without them. A plugin can:

- take part in sign-up (password rules, email verification, a waitlist) through signed webhooks, holds and a small callback API — used by the hosted deployment;
- **write text** as an LLM provider, so a user can draft with, for example, their own Claude Code sign-in instead of an API key;
- offer **scanners** for the apps in 🧩 My Apps.

On the Docker Compose install, each plugin ships a Compose override that the installer adds for you. See [docs/plugins.md](./docs/plugins.md) (§15 LLM providers, §16 Compose, §17 app scanners).

See each subproject's README for details: [BackEnd](./BackEnd/README.md), [Web](./Web/README.md), [FrontEnd](./FrontEnd/README.md). For how `Web` hands off to the Content Editor and what happens from there — the endpoints, payloads and the round trip back — see [docs/content-editor-flow.md](./docs/content-editor-flow.md).

## Documentation

- **Using the app** — the full workflow, stage by stage: [docs/how-to-use.md](./docs/how-to-use.md)
- **Using it from an AI assistant** — connecting with a token or OAuth, every tool and guided workflow, scopes, limits, and how each connection is held to one account: [docs/mcp.md](./docs/mcp.md)
- **Installing with Docker Compose** — the standard install, in full: what the first start creates, backups, other machines, reverse proxies, upgrading, configuration and troubleshooting: [docs/deploy-compose.md](./docs/deploy-compose.md)
- **Architecture** — the components, the request path, where state lives, and what a production deployment looks like: [docs/application-architecture.md](./docs/application-architecture.md)
- **Kubernetes (EKS / DigitalOcean)** — the hosted, multi-user deployment: image build, secrets, manifests, DNS/TLS: [docs/deploy-k8s.md](./docs/deploy-k8s.md)
- **Cutting a release** — the GHCR tag scheme, how to publish an image, the Compose package, provenance and rollback: [docs/release.md](./docs/release.md)
- **Running from a clone** — prerequisites, keys, running BackEnd and Web side by side, and the configuration reference: [docs/deploy-local.md](./docs/deploy-local.md)
- **The Content Editor's wire protocol** — how Web hands off to the editor and what it sends back: [docs/content-editor-flow.md](./docs/content-editor-flow.md)
- **Plugins** — configuration, events, holds, redeem links, the service API, LLM providers, app scanners and running plugins on Compose: [docs/plugins.md](./docs/plugins.md)
- **LLM API keys** — how they're encrypted at rest, and how the Bifrost gateway gives each user a capped, scoped virtual key instead of a shared provider key: [docs/llm-keys.md](./docs/llm-keys.md)
- **Security overview** — the map of every layer, the controls no other document covers, and an honest register of the gaps: [docs/security-management.md](./docs/security-management.md)

## Development

To change the code, run the services from a clone with the native Python toolchain
([uv](https://docs.astral.sh/uv/)) instead of the container:
[docs/deploy-local.md](./docs/deploy-local.md) covers the prerequisites, the one-time
key and database setup, running BackEnd and Web side by side, and rebuilding the
Content Editor. That setup is for development; to simply *run* the app, use the
[Install](#install) steps above.

Tests: `cd BackEnd && uv run pytest tests/ -v` is hermetic. The browser suite in
[QualityAssurance/](./QualityAssurance/README.md) needs both services running.

## Container images

Prebuilt images are published to GitHub Container Registry, so deploying needs no
local build:

```
ghcr.io/locol-media/app-aftercare:<X.Y.Z>  # a release - immutable, use in production
ghcr.io/locol-media/app-aftercare:latest   # newest release; moves
ghcr.io/locol-media/app-aftercare:edge     # newest commit on main; moves
```

The security checks' image is published by the plugins repository, with the same version
as the core release it ships with:
`ghcr.io/locol-media/app-aftercare-plugins-open-source/app-scanner:<X.Y.Z>`.

One image holds all three processes (FastAPI, Streamlit, sqlite-web) under
supervisord. See [docs/release.md](./docs/release.md) for the full tag scheme and how
releases are cut, and [docs/deploy-k8s.md](./docs/deploy-k8s.md) to deploy one.

Each release also carries a **Docker Compose package** —
`app-aftercare-<version>.zip` / `.tar.gz` on the release page — holding a compose file
pinned to that version, so running the app is a download and one command. The container
generates its own JWT keys, database encryption key and accounts database on first start,
so there is no setup step: [docs/deploy-compose.md](./docs/deploy-compose.md). Publishing a
release also asks the plugins repository to build its "with plugins" download on the same
version ([docs/release.md](./docs/release.md)).

## Tech stack

- **BackEnd:** Python, FastAPI, [pydantic-ai](https://ai.pydantic.dev/) (OpenAI/Gemini/Claude/local model providers), SQLite, nested-JWT auth (RS256 signature inside an ECDH-ES+A256KW/A256GCM JWE), Fernet encryption for secrets at rest, and the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) for the assistant interface.
- **Web:** Python, Streamlit.
- **FrontEnd:** TypeScript, [Stencil.js](https://stenciljs.com/), Quill.

## Security

If you're deploying this yourself: set your LLM provider key in the app — register an account, then **⚙️ Config Manager → 🤖 LLMs → App Aftercare Default**, where it is encrypted at rest. Prefer that to editing `BackEnd/config/default/llms/llm.yaml`, which is tracked by git and seeds every user with the same key ([docs/deploy-local.md §4.3](./docs/deploy-local.md#43-the-llm-provider-key)). The Docker Compose install generates fresh keys on its first start and has no TLS of its own — put it behind an HTTPS reverse proxy before anyone else uses it ([docs/deploy-compose.md](./docs/deploy-compose.md)). A development setup from a clone should rotate the JWT keypair and DB encryption key before it holds real data ([docs/deploy-local.md](./docs/deploy-local.md#41-the-keys-it-generates)). See [BackEnd/README.md](./BackEnd/README.md#configuration) for the full configuration reference.

**[docs/security-management.md](./docs/security-management.md) is the entry point.** It maps every layer of the defence — identity, session, tenancy, secrets at rest, spend control, the network edge — says which document owns each one, and covers the controls that have no deep-dive of their own: how per-user database isolation works, how untrusted text is handled, and how the code is scanned. It ends with a register of the gaps that nothing else records.

The three deep-dives it points at are written in plain language and are honest about their own limits: [docs/password-hashing.md](./docs/password-hashing.md) on how passwords are hashed with bcrypt and never stored in recoverable form, [docs/jwt.md](./docs/jwt.md) on the session tokens that keep you logged in afterwards (and the assistant tokens an AI assistant uses instead), and [docs/llm-keys.md](./docs/llm-keys.md) on the credential that costs money — encryption at rest, and the budget-capped Bifrost virtual key that replaces a shared provider key.

## License

Copyright (C) 2026 Locol Media. This project is licensed under the [GNU General Public License v3.0](./LICENSE) — [LICENSE](./LICENSE) is a verbatim copy of the license text, and [COPYRIGHT](./COPYRIGHT) carries the project's own copyright notice and grant.

Third-party components vendored into this repository keep their own licenses — [THIRD-PARTY-NOTICES.md](./THIRD-PARTY-NOTICES.md) lists each one, its version, and the paths it occupies.

`FrontEnd/` is built on [stencil-quill](https://github.com/KillerCodeMonkey/stencil-quill), which remains under its original MIT license — see [FrontEnd/LICENSE](./FrontEnd/LICENSE) and [FrontEnd/VENDOR_README.md](./FrontEnd/VENDOR_README.md). The Locol-specific additions in that folder are covered by this repository's GPLv3 license: `src/index.html` and the Locol files in `src/includes/` (`auth.js`, `dynamic-*`, `grid-master.*`, `prompt-window.*`, `quill-editor-window.js`) — but *not* the vendored Quill files that also live under `src/includes/vendor/`.

**Exception: the plugin contract and the Agent Skill.** [`plugin-contract/`](./plugin-contract/) (schemas, OpenAPI, signed fixtures, the reference verifier), the reference plugin in [`examples/plugins/`](./examples/plugins/) and the Agent Skill in [`examples/agent-skill/`](./examples/agent-skill/) are licensed **Apache-2.0**, as stated in the `LICENSE` and `NOTICE` files in each directory, so plugins in separate, possibly proprietary repositories can build against them. Plugins are separate programs that talk to this application only through that documented JSON-over-HTTP contract ([docs/plugins.md §11](./docs/plugins.md#11-versioning-and-the-licence-boundary)). Contributions to those directories are accepted under Apache-2.0.
