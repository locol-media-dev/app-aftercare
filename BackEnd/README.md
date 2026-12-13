# BackEnd

The FastAPI service that powers App Aftercare. It's the single source of truth for user accounts, per-user data, LLM configuration, and content generation — both the [Web](../Web) (Streamlit) app and the [FrontEnd](../FrontEnd) Content Editor talk to it as their API backend.

See the [root README](../README.md) for how this fits into the overall project, and [docs/deploy-k8s.md](../docs/deploy-k8s.md) for Kubernetes deployment.

## Architecture

Source lives in `src/`, grouped by concern:

**Auth / accounts**
- `jwt_auth.py` — decrypts session tokens with the EC private key, then verifies the RS256 signature inside with the RSA public key (it holds neither the signing key nor the encryption public key — those live with `Web/`), and exposes FastAPI dependencies for extracting the authenticated user. See [docs/jwt.md](../docs/jwt.md).
- `user_management.py` — registration/login against the shared `users` table (bcrypt password hashing). See [docs/password-hashing.md](../docs/password-hashing.md) for a plain-English walkthrough of the hashing and the known gaps.
- `user_models.py` — request/response models for register/login (and the redeem route).
- `shared_db.py` — the one way to reach the shared database (`db/persistent_data.sqlite`): its path, connections with a busy timeout, and `init_shared_schema()` (users, account holds, plugin outbox, redeem tokens, assistant tokens and the OAuth tables), run at startup.
- `holds.py` — account holds: named conditions (e.g. "email not verified") that keep an existing account out until lifted. Login reports them after a correct password; `ensure_user_context` refuses a held account's token (403 `account_on_hold`) when plugins are enabled.
- `plain_text.py` — reduces untrusted short strings (plugin messages) to one bounded line.
- `password_policy.py` — the registration password rule: configurable min/max length (`AFTERCARE_PASSWORD_MIN_LENGTH`/`_MAX_LENGTH`) plus bcrypt's fixed 72-byte limit.
- `domains/identity/` — G1 account self-service (v2 refactor step 8): the 👤 Account page's password and email changes, the data export, closing an account (its shared rows deleted, the user row tombstoned, `user.deleted` sent with `deleted_by: self`) and the start page. Served by `api/v2/account.py`.
- `accounts.py` — deleting an account that never got in, on a plugin's request (CORE-15): only one held by that plugin, never logged in, never given a Bifrost key.
- `sql_identifiers.py` — `quote_identifier()` and the `ALLOWED_TABLES` list every interpolated table name must be in. `safe_paths.py` keeps YAML config reads inside the config root.

**AI assistants (MCP)** (inert unless `AFTERCARE_MCP_ENABLED`) — see [docs/mcp.md](../docs/mcp.md)
- `mcp_flags.py` — the MCP flags and limits, read on every request.
- `assistant_tokens.py` — the assistant's credential: `aca_` tokens a user creates, scopes (read / write / generate) and revokes on Web's **🔌 Connect an AI assistant** page. Only a SHA-256 is stored, in the shared database.
- `mcp_server/` — the MCP server at `/api/mcp` (official MCP Python SDK, stateless Streamable HTTP):
  - `runtime.py` builds the server in the app's lifespan and routes `/api/mcp` to it;
  - `auth.py` turns a bearer token into the user it belongs to;
  - `context.py` holds `@user_tool`, which every tool, prompt and resource wears. It checks scope, holds and limits, **pins the call to the token's user** so nothing in it can reach another account (CORE-45), and turns failures into generic messages;
  - `read_tools.py`, `survey_tools.py`, `project_tools.py`, `idea_tools.py`, `draft_tools.py` and `voice_tools.py` hold the tools, with `lookups.py` for their shared reads;
  - `workflows.py` and `workflows/*.md` hold the guided workflows (MCP prompts), which also render the Agent Skill in [`examples/agent-skill/`](../examples/agent-skill/) (`scripts/build_agent_skill.py`).
- `mcp_oauth.py` — OAuth 2.1 sign-in (authorization code + PKCE) for assistants that can't take a token (`AFTERCARE_MCP_OAUTH_ENABLED`). It issues ordinary assistant tokens. Each connection, and each client registered at `/oauth/register`, belongs to one user.
- `question_sets.py` — reads the survey question sets (`AFTERCARE_QUESTION_SETS_LOCATION`) so the MCP survey tools can ask the same questions Web does.
- `domains/story_discovery/` — D1 story discovery (v2 refactor step 5): the business profile (canonical answers, validated, saved with a version for `If-Match`), its labelled summary for AI prompts, and story ideas generated from it (one row each in `stories`). Served by `api/v2/story_discovery.py` and the MCP survey tools; `story_creation_agent.py` writes the story prompt and parses the reply.
- `domains/campaigns/` — D2 campaigns (v2 refactor step 4): projects (create, rename, archive, delete), their post ideas (one row each in `post_ideas`, changed one at a time, with a list version for `If-Match`), stars, brainstorm snippets and the working list behind the **🔥 Hot List** and the assistant's "Catch me up" (CORE-38, CORE-39, CORE-44). Served by `api/v2/campaigns.py` and the MCP tools.
- `html_markdown.py` — converts drafts between the editor's HTML and the Markdown an assistant reads and writes.

**Plugins** (cloud only; inert unless `AFTERCARE_PLUGINS_ENABLED`) — see [docs/plugins.md](../docs/plugins.md)
- `plugins/registry.py` — loads and validates the operator's `plugins.yaml` and secrets; a bad config blocks registration, never crashes.
- `plugins/egress.py`, `plugins/delivery.py` — which plugin URLs may be called, and the one client that calls them (signed, no redirects, short timeouts, no bodies in logs).
- `plugins/events.py`, `plugins/signing.py` — the event catalogue, per-recipient envelopes, HMAC signatures.
- `plugins/hooks.py` — synchronous decision hooks (allow / reject / hold), run concurrently within a budget.
- `plugins/outbox.py` — durable async events and the background delivery loop.
- `plugins/redemption.py` — single-use redeem links that lift one hold. `plugins/resend.py` lets a held user ask for the link again from the login screen (CORE-14).
- `plugins/ui_actions.py`, `plugins/ui_submissions.py` — buttons a plugin declares beside Help, and queueing what the user submits to that plugin only (CORE-20/21).
- `plugins/service_api.py` — `/api/plugin/v1`, the token-authenticated API plugins call back.
- `plugins/contract.py`, `plugins/contract_spec.py` — the contract version and the generator for the published spec in [`plugin-contract/`](../plugin-contract/).

**Static files**
- `www/` — the Content Editor, built from [`FrontEnd/`](../FrontEnd) and mounted at `/www`.
- `help/` — the user guide as one page, mounted at `/www/help/` (ahead of `/www`). `index.html` and `locol-logo.png` are generated from [`docs/how-to-use.md`](../docs/how-to-use.md) by `scripts/generate_help_page.py`; edit the guide and regenerate, never the HTML. `help.css` is hand-written. It is not under `www/` because the Stencil build empties that folder.

**Per-user data & config**
- `db_manager.py` — manages one SQLite database per user (`db/users/<user_id>.sqlite`), including path sanitization, an async-safe "current user" context (which an MCP call pins, so it can't be switched to another user), and first-time table creation/seeding.
- `llm_selection.py` — which LLM row writes a user's content (**✅ Use for generation**); every pipeline step builds its agent from it (CORE-23).
- `config_manager.py` — the seed configuration: where `config/default/` and an edition profile live, and the merged seed records the loaders read.
- `domains/llm/`, `domains/channels/` — a user's LLM rows (API keys encrypted at rest and only ever returned masked, last 4 characters visible), channels and prompt templates. Served by `api/v2/llms.py` and `api/v2/channels.py`.
- `db_crypto.py` — Fernet encryption helpers used to store LLM API keys at rest. A value that won't decrypt is never assumed to be plaintext and never written back: `decrypt_value()` raises `UndecryptableValue`, and `decrypt_or_none()` returns `None` for callers that are only scanning for a marker prefix.
- `load_channels.py`, `load_llms.py`, `load_prompts.py` — sync the default YAML config (see below) into a user's tables.
- `bifrost_manager.py` — gives the LLM row named **`App Aftercare Default`** a per-user [Bifrost](https://docs.getbifrost.ai/) virtual key, creating the customer and key if they don't exist and reusing them if they do, then repoints the row at the gateway (`APIstyle: openai`, `APIurl: <bifrost>/v1`, `APIkey:` the virtual key). Runs on registration and again from `db_manager.ensure_user_defaults_seeded()`, so it self-heals; once the row holds a key it costs one `SELECT`. Off unless `AFTERCARE_BIFROST_URL` is set; failures are logged (with a backoff) and never block a request. `load_llms.py` skips resyncing rows holding a virtual key so a config reload can't revert the routing.

  > The marker name couples the code to `config/default/llms/llm.yaml` — change one and you must change the other, or provisioning silently finds nothing.
- `domains/voice/` — D5 voice (v2 refactor step 6): saved writing styles (name ≤ 80, prompt ≤ 5,000 characters), the writing-sample analyser and layering a voice onto an agent's system prompt. Served by `api/v2/voices.py` and the MCP voice tools. A project's voice is `projects.voice_id` (D2).
- `domains/app_health/` — D4 My Apps (v2 refactor step 7): apps and the App survey (`apps.py`), scanner settings, runs and findings (`scans.py`), the plain-words lines (`scan_wording.py`), output cleaning (`scan_output.py`) and the AI readings (`scan_explain.py`). `model.py` validates options and schedules; `service.py` owns the Scanners tab, the board, ▶ run, ✨ recommended, ▶ run all and stuck-run expiry; `repository.py` holds the shared `scan_run_index` and `app_scanner_schedules`. `plugins/app_scanner.py` is now only the adapter to the plugins (catalogue, `scan.requested`, `scanner.folders`, the plugin's reports). Served by `api/v2/apps.py`.
- `llm_urls.py` — which URL a user's LLM row may name (http(s); private addresses refused with `AFTERCARE_LLM_URL_DENY_PRIVATE`).
- `business_models.py`, `brainstorm_models.py` — survey value helpers.
- `quill_delta.py`, `quill_op.py`, `quill_html_to_delta.py` — convert LLM HTML output to/from the Quill editor's Delta format, so generated content drops straight into the Content Editor.

**LLM invocation**
- `llm.py` — the `LLM` class wrapping `pydantic-ai`: loads a config row (decrypting its API key), sets the right provider env var (`OPENAI_API_KEY` / `GOOGLE_API_KEY` / `ANTHROPIC_API_KEY`) based on the config's `APIstyle`, and invokes the model with retry/backoff on HTTP 429s.
- `prompt.py` — builds prompt strings from templates.

**Content-generation agents**
- `rag_run.py` — the primary content-generation agent (`invoke()`/`save_content()`), recording results to history.
- `brainstorm_agent.py`, `brainstorm_content_snippet.py` — brainstorming ideas and content snippets for a campaign.
- `story_creation_agent.py` — turns business-survey answers into personal story ideas.
- `find_your_voice.py` — turns 300–20,000 characters of the user's own pasted writing into a recommended voice prompt, using the LLM the user chose for generation. The samples are fenced with delimiters in the prompt and never stored. Only a voice the user saves is kept.
- `generate_project_items.py` — merges selected brainstormed ideas into a project's content items.

FastAPI wiring lives in `main.py`: CORS, `slowapi` rate limiting (5/hour registration, 10/minute login, the per-user LLM limits above), the MCP dispatcher for `/api/mcp` and the OAuth routes, static file mounting of `www/` (the built [FrontEnd](../FrontEnd) Content Editor, served at `/www/index.html`), and an `ensure_user_context` dependency that nearly every route uses to authenticate the caller and set up their per-user database context.

> **Security note:** four endpoints that used to exist here were removed because they were unauthenticated. Three were admin-style and could delete/create arbitrary user data: `/api/recreate-users-table`, `/api/init-user-database/{user_id}` and `/api/set-current-user/{user_id}`. `init_user_database` and `set_current_user` are still used internally (during registration and JWT authentication respectively), just not exposed as routes; `recreate_users_table` has been deleted outright, since reissuing user ids orphans the `db/users/<user_id>.sqlite` files named after them.
>
> The fourth, `/api/current-user`, reported session state with no token. It was deleted rather than authenticated: giving it `ensure_user_context` would have made it echo back the `user_id` from the token the caller had just presented, which is no information they did not already hold. Nothing called it. [`tests/test_route_auth.py`](tests/test_route_auth.py) now asserts that every `/api/` route carries the dependency (or, under `/api/plugin/`, the plugin-token dependency `ensure_plugin_client`, never both), with an explicit allowlist for register, login, the redeem route and the resend-link route, so a future route added without it fails the suite. The MCP tools have the same kind of guard: every handler must wear `@user_tool`, and none may take a user-selecting parameter.

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `AFTERCARE_BACKEND_PORT` | `8000` | Port this service listens on when started with `python src/main.py`. `Web` reads the same variable to build its default `AFTERCARE_API_URL`, so a local run only needs it set once. Launching via the uvicorn CLI instead (as `run-web-debug.ps1` does) uses `--port`. |
| `AFTERCARE_USER_DB_PORT` | `8081` | Port `start_user_db.sh` serves a single user's database on. |
| `AFTERCARE_CONFIG_LOCATION` | `./config` | Root directory for default YAML config (channels/LLMs/prompt templates). |
| `AFTERCARE_CONFIG_PROFILE` | *(unset — `config/default/` only)* | Edition seed overlay. Records in `<AFTERCARE_CONFIG_LOCATION>/<profile>/{channels,llms,promptTemplates}/` are added to the default seed, and a record with the same `id` replaces the default one. Docker Compose sets `personal`, which adds example LLM rows, and the cloud leaves it unset. The name must match `^[a-z0-9-]{1,32}$`; anything else is logged and ignored. See `src/config_manager.py`. |
| `AFTERCARE_JWT_KEYS_LOCATION` | `../keys` | Directory containing `enc_private_key.pem`, used to decrypt session tokens, and `public_key.pem`, used to verify the signature inside them. Both issued by `Web/`. |
| `AFTERCARE_DB_ENCRYPTION_KEY_LOCATION` | `../keys` | Directory containing `db_encryption.key`, used to encrypt LLM API keys at rest. |
| `AFTERCARE_BIFROST_ENABLED` | *(unset — falls back to `AFTERCARE_BIFROST_URL`)* | Whether users are routed through Bifrost. Unset means on if `AFTERCARE_BIFROST_URL` is set, which keeps older deployments and local runs behaving as before; `false` turns it off even with a URL set. Turning it off only stops new provisioning — users already provisioned keep routing through the gateway. |
| `AFTERCARE_BIFROST_URL` | *(empty — feature off)* | Base URL of a [Bifrost](https://docs.getbifrost.ai/) LLM gateway; required whenever the flag above is on. Registration then provisions a Bifrost customer and virtual key per user and points their default LLM at the gateway — see `bifrost_manager.py`. |
| `AFTERCARE_BIFROST_ADMIN_TOKEN` | unset | Bearer token for Bifrost's governance API. Only sent if set; Bifrost's admin API is unauthenticated by default. |
| `AFTERCARE_BIFROST_DEFAULT_MODEL` | *(unset — falls back to the seeded row's own `model`)* | Model a provisioned LLM is pointed at, in Bifrost's `provider/model` form. The user's virtual key is scoped to exactly this provider and model, so the prefix is what decides which upstream serves a call; with neither this nor a `model:` on the row, provisioning is skipped. Changing it only affects users who register afterwards. |
| `AFTERCARE_BIFROST_BUDGET_MAX_LIMIT` | *(empty — uncapped)* | Spend cap in **dollars** put on each virtual key at creation. |
| `AFTERCARE_BIFROST_BUDGET_RESET_DURATION` | `1M` | Reset period for that cap — `30s`, `5m`, `1h`, `1d`, `1w`, `1M` or `1Q`. |
| `AFTERCARE_BIFROST_TIMEOUT` | `5` | Seconds to wait on each governance call during registration. |
| `AFTERCARE_BIFROST_RETRY_INTERVAL` | `300` | Seconds a user is left alone after a failed provisioning attempt, so a Bifrost outage doesn't add a timed-out call to every request. |
| `AFTERCARE_CORS_ALLOW_ORIGINS` | *(empty — no origin allowed)* | Comma-separated origins allowed to call the API from a browser. Empty leaves the CORS middleware inert, which is the intended state: the Content Editor is served from `/www` by this same app, and `Web` calls the API server-side where CORS never applies. Only set it if `AFTERCARE_WWW_URL` and `AFTERCARE_API_URL` point at different hosts — see [docs/security-management.md §7](../docs/security-management.md#7-the-network-edge) first, since the empty allowlist is one of three things standing in for a CSRF token. |
| `AFTERCARE_API_DOCS_ENABLED` | *(unset — off)* | FastAPI's interactive docs at `/docs` and `/redoc`. Off by default: a "try it out" console on a published port is for debugging. `run-web-debug.ps1` turns them on locally. The OpenAPI document at `/openapi.json` is always published. |
| `DEBUG` | unset | Truthy values (`true`/`1`/`yes`) enable verbose LLM/agent logging. |
| `AFTERCARE_PASSWORD_MIN_LENGTH` | `6` | Shortest password accepted at registration, in characters (after NFKC). Web reads it too, for the form hint. A deliberately low floor; the cloud password-policy plugin enforces more. See `src/password_policy.py`. |
| `AFTERCARE_PASSWORD_MAX_LENGTH` | `64` | Longest, in characters. A fixed 72-byte limit (bcrypt) applies on top. Invalid values: both fall back to 6/64, with an `[ERROR]`. |
| `AFTERCARE_QUESTION_SETS_LOCATION` | `../Web/question-sets` (from `BackEnd/`) | Where BackEnd reads the survey question sets, for the MCP survey tools. The default is the directory Web reads, which is also where k8s mounts the question-sets ConfigMap, so it rarely needs setting. See `src/question_sets.py`. |
| `AFTERCARE_RECENT_ITEMS_LIMIT` | `5` | How many recently worked-on post ideas the working list returns (**🔥 Hot List**, MCP "Catch me up"), 1–20. See `src/domains/campaigns/service.py`. |
| `AFTERCARE_LLM_URL_DENY_PRIVATE` | *(unset — off)* | When `true`, an LLM row's URL must resolve to public addresses: localhost, dotless in-cluster names (`bifrost`, `sqlite-web`) and private ranges are refused with 422 `invalid_url`. The k8s ConfigMap sets it; Compose leaves it off so a local model server works. Any URL must be http(s). See `src/llm_urls.py`. |
| `AFTERCARE_LLM_RATE_LIMIT` | `20/minute` | Per-user ceiling on each route that calls an LLM (drafting, re-prompting, story and post ideas, voice analysis). MCP tools that reach an LLM share it. |
| `AFTERCARE_LLM_BATCH_RATE_LIMIT` | `5/minute` | Per-user ceiling on `POST /api/v2/projects/{id}/drafts:generate`, which makes one LLM call per selected idea, and on MCP `generate_drafts`. |
| `AFTERCARE_MCP_ENABLED` | *(unset — off)* | The MCP interface for AI assistants: `/api/mcp` and the assistant token routes, and Web's **🔌 Connect an AI assistant** page. Read by Web too. Compose turns it on. See [docs/mcp.md](../docs/mcp.md). |
| `AFTERCARE_MCP_OAUTH_ENABLED` | *(unset — off)* | OAuth 2.1 sign-in for MCP clients that connect only that way (claude.ai connectors). Needs `AFTERCARE_MCP_ENABLED` and `AFTERCARE_WEB_URL`. Read by Web too, for the consent screen. See `src/mcp_oauth.py`. |
| `AFTERCARE_MCP_MAX_TOKENS_PER_USER` | `10` | Live assistant tokens one user may hold. See `src/assistant_tokens.py`. |
| `AFTERCARE_MCP_MAX_DRAFTS_PER_CALL` | `3` | Ideas one MCP `generate_drafts` call may draft. They run one after another, each up to `AFTERCARE_LLM_REQUEST_TIMEOUT`, so raise this only together with the ingress read timeout. |
| `AFTERCARE_MCP_RATE_LIMIT` | `120/minute` | Ceiling on all MCP calls per assistant token. LLM tools also count against the per-user LLM limits, shared with their REST routes. See `src/mcp_server/context.py`. |
| `AFTERCARE_PLUGINS_ENABLED` | *(unset — off)* | Webhook plugins. Everything below is ignored unless this is truthy. See [docs/plugins.md](../docs/plugins.md). |
| `AFTERCARE_PLUGINS_CONFIG_LOCATION` | `./config/plugins` | Directory holding `plugins.yaml`. |
| `AFTERCARE_PLUGINS_SECRETS_LOCATION` | `../keys/plugins` | Directory holding each plugin's signing secret / API token files. |
| `AFTERCARE_WEB_URL` | *(required with plugins or MCP OAuth)* | Web's public origin, used in redeem links and as the OAuth consent page. Registration is refused while it's missing and plugins are on. |
| `AFTERCARE_PLUGINS_SYNC_BUDGET_SECONDS` | `5` | Overall budget for one sync decision hook (max 9; must stay under Web's 10s register timeout). |
| `AFTERCARE_PLUGINS_MAX_ATTEMPTS` | `8` | Async delivery attempts before a row is dead. |
| `AFTERCARE_PLUGINS_OUTBOX_RETENTION_DAYS` | `30` | Days delivered and dead outbox rows (which hold emails) are kept. |
| `AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS` | *(empty)* | Comma-separated hosts allowed over plain http besides Services in core's own namespace. |
| `AFTERCARE_POD_NAMESPACE` | *(unset)* | Core's k8s namespace (downward API); plain http is allowed only to Services in it. |
| `AFTERCARE_CLUSTER_DOMAIN` | `cluster.local` | Cluster DNS suffix for the same-namespace match. |
| `AFTERCARE_SELF_SERVICE_NAME` | `aftercare-service` | Core's own Service name, which plugins may never use. |

`config/default/` holds the seed data loaded into every new user's database on first registration:
- `channels/channels.yaml` — the channels content can target. Each record has an
  `id`, a `name` and `tags`. It can also have these optional fields:
  - `description` (one line);
  - `content_types` (a list);
  - `guidance` (multi-line text sent to the model, at most 4000 characters);
  - `max_length` (characters, advisory);
  - `enabled` (default `true`).

  Unknown fields are ignored with a warning. See `src/channels.py`.
- `llms/llm.yaml` — available LLM configs (id, name, `APIstyle`, API key, optional URL/model). It ships with a placeholder key. **Prefer setting your real key in the app** (register, then ⚙️ Config Manager → 🤖 LLMs → `App Aftercare Default`), where it is encrypted at rest and belongs to one account — this file is tracked by git and seeds every user with the same key. See [docs/deploy-local.md §4.3](../docs/deploy-local.md#43-the-llm-provider-key).
- `promptTemplates/*.yaml` — prompt templates used for content generation.

### Prompt template tags

A template's tags decide where it is used:

| Tag | Meaning |
|---|---|
| `platform:<Channel>` | A **drafting** template for that channel. It matches the channel's name or id, case-insensitively. |
| `platform:*` | The **generic drafting** template. It's used for an idea whose channel has no template of its own, and the draft is labelled "(generic)". |
| `draft:primary` | Breaks a tie when several drafting templates match one channel. Without it, the lowest id wins. |
| any other tag | An **editor** template. It's offered in the Content Editor for every channel that shares a tag with it, whether a channel name, a category such as `Social`, or a `tone:…` tag. |

A drafting template is filled with `{Title}`, `{Description}`, `{Goal}`, `{Platform}`,
`{ContentType}`, `{ChannelGuidance}` and `{MaxLength}` (`src/prompt.py`). Any other
`{Name}` is left as written, and `{{`/`}}` are literal braces. Placeholders using `.`
or `[` (for example `{Title.__class__}`) are refused when a template is saved and
skipped when seeding.

## Running locally

One-time setup (from the repo root, if not already done):

```powershell
./scripts/setup-local.ps1                       # macOS/Linux: ./scripts/setup-local.sh
```

This generates the JWT key pairs and database encryption key, creates the shared accounts database, syncs dependencies, and prompts for an LLM provider key. It skips anything already set up, so it is safe to re-run. See [docs/deploy-local.md §4](../docs/deploy-local.md#4-one-time-setup) for what each step does and how to run them individually.

Then start the service:

```bash
cd BackEnd
uv run python src/main.py
```

The API is served on `http://localhost:8000`, with interactive docs at `http://localhost:8000/docs`. See the repo-root `run-web-debug.ps1` for a script that starts both `BackEnd` and `Web` together.

## Tests

```bash
cd BackEnd
uv run pytest tests/ -v
```

Covers the session-token format (`tests/test_jwt_auth.py`), the rule that every `/api/` route requires a token (`tests/test_route_auth.py`), registration and holds, and the plugin architecture (`test_plugin_registry.py`, `test_egress.py`, `test_delivery.py`, `test_hooks.py`, `test_outbox.py`, `test_redemption.py`, `test_service_api.py`, and `test_plugin_contract_spec.py`, which fails if [`plugin-contract/`](../plugin-contract/) drifts from the code), the help page (`test_help_page.py`: it matches the guide, and every Help link lands on a real section), projects, ideas and stars (`test_campaigns.py`), and the MCP interface: assistant tokens, the endpoint, every tool group, the guided workflows, OAuth and the one-user binding (`test_assistant_tokens.py`, `test_mcp_*.py`; `test_mcp_catalogue.py` pins the catalogue to the master story). The suite is hermetic — fixtures generate throwaway keys and put the databases in temp directories, a local `http.server` on 127.0.0.1 stands in for plugins, and nothing needs `keys/`, real DNS or a running service. Must be run from `BackEnd/`: `main.py` mounts `www/` and `help/` by relative path at import time.

## API overview

A representative (non-exhaustive) list of endpoints:

- **Auth:** `POST /api/register-user`, `POST /api/login-user`, `POST /api/holds/redeem` (public, rate-limited). A refused registration is a problem: 422 `registration_refused` (with `detail.reasons`), 409 `username_taken`, 503 `registration_unavailable` or 500 `registration_failed` (with a log `reference`); never a 200. The login response has no token: Web mints it
- **Account (v2):** `GET /api/v2/account`, `PATCH /api/v2/account/password` (`{current_password, new_password}`), `PATCH /api/v2/account/email` (`{password, email}`), `POST /api/v2/account:export` (`{password}`: everything stored, LLM keys masked, as a download), `DELETE /api/v2/account` (`{password}`: the user's file and shared rows go, the username stays taken, plugins hear `user.deleted`). Each asks for the password again (403 `password_incorrect`) and is limited to 5 an hour per user. A token whose account is gone gets 401 `account_gone`. `GET`/`PUT /api/v2/account/start-page` (`home` or `hot_list`, CORE-47)
- **Plugin service API:** `/api/plugin/v1/*` — plugin token, not a user token; see [docs/plugins.md §9](../docs/plugins.md#9-the-plugin-service-api)
- **LLMs (v2):** `GET/POST /api/v2/llms` (`?include_providers=true` adds usable LLM-provider models; keys are masked), `GET/PATCH/DELETE /api/v2/llms/{llm_id}` (404 `llm_not_found`, 409 `id_taken`), `POST /api/v2/llms/{llm_id}:test` (one short call with the stored settings, or with unsaved `{APIstyle, APIkey, APIurl, model}` over them; 502 `llm_unreachable`, `llm_rejected` or `llm_error`; nothing is saved), `GET/PUT /api/v2/llm-selection`, `GET /api/v2/llm-providers`
- **Channels and templates (v2):** `GET/POST /api/v2/channels` (`?enabled=`), `GET/PATCH/DELETE /api/v2/channels/{channel_id}` (a channel that ideas use is 409 `in_use` unless `?reassign_to=<channel_id>` moves them first), `GET/POST /api/v2/templates`, `GET/PATCH/DELETE /api/v2/templates/{template_id}`
- **Features (v2):** `GET /api/v2/features` (`{app_health, assistants}`: which optional areas this install has on, so Web can hide what isn't there)
- **Lists (v2):** project and idea lists take `?limit=1-200&cursor=` and return `next_cursor` while there are more; without `limit` they return everything
- **Business profile and stories (v2):** `GET /api/v2/profile` (`{answers, completeness, version}`), `PATCH /api/v2/profile` (`{answers}`: only the answers that change, `null` clears one; validated against the questionnaire, 422 `invalid_answers`; `If-Match` required, 428 without it, 412 `version_mismatch` when stale), `GET /api/v2/questionnaires/business`, `GET /api/v2/stories`, `GET /api/v2/stories/{story_id}`, `POST /api/v2/stories:generate` (`{confirm_replace}`; reads the saved profile; 422 `profile_incomplete`, 409 `confirm_required` when a set exists)
- **Drafts (v2):** under `/api/v2/projects/{project_id}`: `POST /drafts:generate` (up to 25 idea ids), `GET /ideas/{idea_id}/draft` (current), `GET /ideas/{idea_id}/drafts` (history, paged), `POST /ideas/{idea_id}/drafts:revise`, `POST /ideas/{idea_id}/drafts` (save by hand). Saves and re-prompts must send `base_version_id` (`null` only for an idea with no draft yet; leaving it out is 422) and get 409 `stale_version` when it isn't current
- **Projects (v2):** `GET/POST /api/v2/projects` (`?archived=true` for archived ones), `GET/PATCH/DELETE /api/v2/projects/{project_id}` (rename, set voice; delete cascades ideas, stars, snippets and drafts), `POST /api/v2/projects/{project_id}:archive` and `:restore`. Survey answers: `PATCH /api/v2/projects/{project_id}/survey` (`{survey_data, survey_type?}`: replaces the answers; the question set stays the one chosen at creation and can't be sent)
- **Post ideas (v2):** under `/api/v2/projects/{project_id}`: `GET /ideas` (`{items, version}`), `POST /ideas:generate` (`{confirm_replace}`; 409 `confirm_required` when ideas exist), `POST /ideas` (add one), `PATCH`/`DELETE /ideas/{idea_id}`, `PUT /ideas/{idea_id}/star`, `GET`/`POST /ideas/{idea_id}/snippets`. Idea writes need `If-Match` with the list version: without it they're 428 `precondition_required`, and a stale one is 412 `version_mismatch` with the current `version`. `PATCH /api/v2/profile` works the same way. `GET /api/v2/working-list?recent=1-20` is the Hot List
- **Voices (v2):** `POST /api/v2/voices:analyse` (`{samples}` → `{suggested_prompt}`; 422 `invalid_samples`), `GET/POST /api/v2/voices`, `GET/PATCH/DELETE /api/v2/voices/{voice_id}` (404 `voice_not_found`). A project's voice: `PATCH /api/v2/projects/{project_id}` `{voice_id}`
- **Defaults and templates (v2):** `POST /api/v2/defaults:restore` (`{kinds: [channels, llms, templates]}`: adds missing seed rows only, never updates or deletes), `GET /api/v2/channels/{channel}/templates` (the editor's templates, by channel id or name)
- **My Apps (v2, only with an app_scanner plugin; otherwise every route is 404, and `GET /api/v2/features` says `app_health: false`):** `GET/POST /api/v2/apps` (`{available, apps}`), `GET/PUT/DELETE /api/v2/apps/{app_id}`, `GET /api/v2/questionnaires/app`, `GET /api/v2/app-folders?path=` (📁 Browse…), `GET /api/v2/scanners`; under `/api/v2/apps/{app_id}`: `GET /board`, `GET/PUT /scanners`, `PUT /scanners/{plugin}/{scanner}`, `POST /scanners/{plugin}/{scanner}/run`, `POST /recommended`, `POST /run-all`, `GET /results`, `GET /runs?scanner=`, and per run `GET /runs/{run_id}`, `GET /runs/{run_id}/output`, `POST /runs/{run_id}/explain`, `POST /runs/{run_id}/findings/{fingerprint}/explain`. A run asked for through another app is 404
- **Plugin UI actions:** `GET /api/v2/plugin-ui/actions`, `POST /api/v2/plugin-ui/actions/{plugin}/{action_id}`
- **AI assistants** (with `AFTERCARE_MCP_ENABLED`): `GET/POST /api/v2/assistant-tokens`, `DELETE /api/v2/assistant-tokens/{token_id}`, and the MCP endpoint `/api/mcp`, which takes an assistant token, not a session JWT
- **OAuth** (with `AFTERCARE_MCP_OAUTH_ENABLED`): public `/.well-known/oauth-authorization-server`, `/oauth/authorize`, `/oauth/token`, `/oauth/register`, `/oauth/revoke`; and, for Web's consent screen, `GET /api/v2/oauth/requests/{request_id}`, `POST /api/v2/oauth/approve`

Nearly all routes require a bearer JWT (see `Web/` for how tokens are issued). The MCP endpoint and the plugin service API each take their own token instead.

Errors are RFC 9457 `application/problem+json`: `{type, title, status, detail, code}`, where `detail` is what the route raised (a string, or a dict such as `{"message", "problems"}`) and `code` is a stable, machine-readable name (`not_found`, `validation_failed`, `rate_limited`, `account_on_hold`, …). Validation failures add `problems: [{field, message}]`; an unexpected server error says only *Something went wrong on our side* and gives a `reference` that matches the log line. See [`src/api_errors.py`](src/api_errors.py).

## Container / production

The repo-root `Dockerfile` builds both `BackEnd` and `Web`, and `supervisord.conf` runs three processes: the Streamlit `Web` app (default port 8501), this FastAPI service (default 8000), and a `sqlite-web` admin UI (default 8080) over the shared database. Each takes its port from an env var (`AFTERCARE_WEB_PORT`, `AFTERCARE_BACKEND_PORT`, `AFTERCARE_SQLITE_WEB_PORT`) whose default is set in the `Dockerfile` — supervisord won't start if one is unset, so override them rather than clearing them. See [docs/deploy-k8s.md](../docs/deploy-k8s.md) for Kubernetes-specific setup.
