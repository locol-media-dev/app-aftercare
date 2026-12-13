# Plugin contract changelog

Versions follow semver: minor releases only add, major releases change or remove.
Each entry names the core release it shipped in.

## 2.2.0

Additions only (the v2 refactor's step 8: 04a §3 G3, API-GAP-27). A 2.1 plugin keeps
working: it doesn't subscribe to the new events, so it never receives them.

- **Six content events, async, version 1, ids only.** Subscribe in plugins.yaml like any
  async event. Nothing a user wrote travels: a plugin that needs the text must get it
  some other way, or do without.
  - `profile.saved`: `{user_id, version}`, after the business profile is saved.
  - `stories.generated`: `{user_id, set_id, story_ids}`, after a new story set replaces
    the old one.
  - `project.created`: `{user_id, project_id, question_set}`.
  - `ideas.generated`: `{user_id, project_id, idea_ids, list_version}`, after the AI
    replaces a project's post ideas. `idea_ids` are in series order.
  - `content.generated`: `{user_id, project_id, versions: [{idea_id, version_id,
    origin}]}`, once per drafting batch (every idea drafted) and once per revision.
  - `content.saved`: `{user_id, project_id, idea_id, version_id, origin}`, when text
    written by hand, or by an assistant, becomes an idea's newest version.
- These come from changes to a user's own database, which can't share a transaction
  with the outbox. They are recorded just after the change commits, so (unlike
  `user.registered`) a crash in between can lose one. Delivery after that is the same
  at-least-once as every async event: deduplicate on `delivery_id`.
- **`user.deleted`**: `deleted_by` may now be `"self"`, when the account's owner deleted
  it (`DELETE /api/v2/account`). Purge as before.
- Fixtures: `fixtures/deliveries/<event>.valid.json` for each new event.

## 2.1.0

Additions only (CORE-70). A 2.0 plugin keeps working: it answers the new call with
something that isn't a folder list, and core treats that as "browsing isn't available".

- **`scanner.folders` v1**, a sync scanner call to plugins that declare `app_scanner`.
  It powers **📁 Browse…** beside the App survey's *Folder path on this computer*.
  `data` is `{user_id, path?}`. Without `path`, answer with your allowed root folders;
  with one, the folders directly inside it. Answer within 3 seconds, at most 256 KB:
  `{folders: [{name, path}], parent?, truncated?, message?}`
  (`schemas/scanner-folders-answer.schema.json`). Every `path` must pass the App
  survey's own check (absolute, no `..`, no NUL, at most 500 characters), or core drops
  it. Core keeps at most 500. A refusal is a `message` with no folders.
- Fixtures: `fixtures/deliveries/scanner.folders.valid.json`, and
  `fixtures/scanner/{accepted,rejected}/folders-*.json`.

## Install manifest 1 (contract stays 2.0.0)

Additions only, and outside the runtime contract: events, answers, headers and the
plugin service API are unchanged, so `VERSION` stays 2.0.0.

- `install/`: the **install manifest**, `aftercare-install.yaml` (CORE-67). A plugin
  folder carrying one can be installed by core's Compose installer (CORE-66). It
  declares the plugin's override, its `plugins.yaml` entry, its service name, its `.env`
  questions and an optional `after_start` script. It has a schema, valid and invalid
  fixtures, and a README with the rules a schema can't express.
- Versioned on its own (`install_manifest: 1`), because it describes installation, not
  the wire.

## 2.0.0

The product is renamed from Locol Content AI to App Aftercare (CORE-65). Only names
change. Events, payloads, answers and the plugin service API are exactly as in 1.5.0.
It's a major release because a 1.x plugin can't read 2.0 headers:

- Headers: `X-Locol-Signature`, `X-Locol-Timestamp`, `X-Locol-Event`, `X-Locol-Delivery`
  and `X-Locol-Contract-Version` are now `X-Aftercare-…`, with the same values and the
  same signing.
- `verify.py` reads the new headers and accepts major version 2.
- The published test-only signing secret is now
  `aftercare-plugin-contract-test-only-secret-never-deploy`, so every signed fixture is
  regenerated.
- Plugin env vars in the examples are `AFTERCARE_*` (were `LOCOL_*`).

To upgrade a plugin, re-vendor `verify.py` and the fixtures, rename the headers it reads,
and declare `contract: "^2.0"`.

## 1.5.0

Additions only. Plugins built for 1.0 … 1.4 keep working, and a 1.4 scanner's runs
look exactly as they did.

- **Scan progress** (CORE-62). `PUT /scans/{run_id}/status` takes three optional fields:
  - `step`: what the scan is doing now, in plain words, at most 120 characters, for
    example "Downloading the checks (first time only)";
  - `progress`: 0–100, percent through the current step, only when the scanner can
    really tell;
  - `output` (below).

  Report `status: running` again with a new `step` at each stage. A repeated `running`
  doesn't move the status. A new label starts a timeline entry (core keeps the last
  20), and resets `progress`. Send at most one status call every 5 s per running scan:
  that's 12 a minute, under the 120/minute plugin limit.
- **Scanner output** (CORE-62). `output` on the status call and on
  `PUT /scans/{run_id}/result`:
  - it's the scanner's console output so far, as plain text, and each call
    **replaces** what's stored;
  - core keeps the last 64 KB, strips ANSI and control characters, and masks common key
    shapes;
  - users see it as plain text under "Technical details", and CORE-63's reading quotes
    its last 8 KB (with the app's paths and addresses removed) to the user's own LLM;
  - more than 1 MB in one call is a 422.

  **Mask secrets before sending.** The rule for findings (no secret values, no code
  snippets) now covers `output` too. Core's masking is a backstop for the obvious
  shapes, not a substitute.
- **Plain words.** The `message` on a `failed` status and on a result is shown to people
  who aren't technical. Say what went wrong, or what was checked, in a sentence:
  "Nuclei had no checks to run: downloading them failed", not "exit code 1".

## 1.4.0

Additions only. Plugins built for 1.0 … 1.3 keep working.

- **App scanners** (`plugins.yaml`: `app_scanner: {}` on a plugin entry, CORE-57): a
  plugin can offer scanners that check the apps users describe in My Apps. Core names
  none: each scanner's name, explanation, needs, option questions and defaults come
  from the plugin. The block has no keys yet
  (`schemas/plugins-yaml-app-scanner.schema.json`). An app_scanner plugin needs an
  `api_token_file`, and may leave `subscriptions` out.
- **Scanner calls.** Two envelope types core *sends to* an app_scanner plugin: sync
  only, never in the outbox, not subscribable.
  - **`scanner.catalogue` v1**, 3 s:
    - `data` is `{user_id}`;
    - the answer is `{scanners: [...]}` (`schemas/scanner-catalogue-answer.schema.json`),
      up to 256 KB;
    - core caches it for 5 minutes per user.
  - **`scan.requested` v1**, 3 s:
    - `data` is `{run_id, user_id, app_id, scanner, trigger, target, options}`;
    - `target` is built from the app's saved App survey when the run is created:
      `{code: {kind: local_path|git_url, value}?, urls: {local?, public?}, app_kind,
      api_spec_url?, owner_confirmed}`. **It carries user data**: a folder path on the
      owner's machine and the app's addresses. Use it for the scan; don't log it;
    - the answer is `{accepted: true}` or `{accepted: false, code, message}`, with the
      codes `busy`, `target_not_allowed`, `not_ready` and `invalid`
      (`schemas/scan-requested-answer.schema.json`).
- **Events, to the owning app_scanner plugin only** (async, outbox, implicit
  subscription): `app.scanner.configured` v1 `{user_id, app_id, scanner, schedule}`,
  `app.scanner.removed` v1 `{user_id, app_id, scanner}` and `app.deleted` v1
  `{user_id, app_id}`. Ids and the schedule only, never answers, paths or addresses.
- **Service API routes**, for app_scanner plugins (403 otherwise):
  - `GET /app-scanner/schedules?limit=&cursor=`: every schedule that isn't Off for the
    caller's scanners, paged, to rebuild timers after a restart;
  - `POST /users/{user_id}/apps/{app_id}/scanners/{scanner}/scans`: a run for a due
    schedule, answering `{run_id, target, options}` with the app's *current* target,
    or 404 `not_scheduled`;
  - `PUT /scans/{run_id}/status` `{status: running|skipped|failed|cancelled, message}`
    (forward only; 409 `finished` once done);
  - `PUT /scans/{run_id}/result` `{summary, findings, truncated, scanner_version, message?}`:
    at most 500 findings (413 beyond), each `{severity, title, location, rule_id, fix,
    reference_url?}`. **Never a secret value, a code snippet or response content.**

  A run id that core didn't issue to the caller is a 404. These are the first service
  API routes that write a user's own data, and they reach only that run's rows.
- **Fixtures** in `fixtures/scanner/accepted/` and `fixtures/scanner/rejected/`, and a
  delivery fixture per new envelope type.

## 1.3.0

Additions only. Plugins built for 1.0, 1.1 or 1.2 keep working.

- **LLM providers** (`plugins.yaml`: `llm_provider` on a plugin entry): a plugin can
  write text for users in place of an LLM API that core calls with a key. Which
  service sits behind it is up to the plugin: a command-line tool signed in to the
  owner's subscription, a local model server, anything else. The shape is published
  as `schemas/plugins-yaml-llm-provider.schema.json`:
  - `timeout_seconds`: the `llm.generate` deadline, at most `LOCOL_LLM_REQUEST_TIMEOUT`
    less 10 (170 by default);
  - `default_when_ready`: users who haven't chosen an LLM get this provider while it
    answers ready and accepts them.

  A provider-only plugin may leave `subscriptions` out.
- **Provider calls.** Two new envelope types that core *sends to* a provider. They
  aren't events: they can't be subscribed to, they're sync only, and they're never
  stored in the outbox. They're signed and verified exactly like deliveries.
  - **`llm.status` v1**, 3 s timeout:
    - `data` is `{user_id, username}`;
    - the answer is `{ready, accepts_user, models: [{id, label}], message?}`
      (`schemas/llm-status-answer.schema.json`);
    - core caches it for 30 s per user.
  - **`llm.generate` v1**:
    - `data` is `{user_id, username, request_id, model, system, prompt,
      max_output_chars}`;
    - the answer is `{text}` or `{error: {code, message?}}`, with the codes
      `not_ready`, `not_allowed`, `usage_limit`, `timeout` and `failed`
      (`schemas/llm-generate-answer.schema.json`);
    - answers may be up to 512 KB;
    - **it carries user content**: the prompt holds the user's survey answers and
      drafts. Don't log or keep it.
- **Answer fixtures** in `fixtures/llm/accepted/` and `fixtures/llm/rejected/`.

## 1.2.0

Additions only. Plugins built for 1.0 or 1.1 keep working.

- **UI actions** (`plugins.yaml`: `ui_actions` on a plugin entry): up to three
  buttons, shown beside the Help button on every screen for logged-in users. Each
  opens a dialog of 1-5 declared fields: `choice` (a radio group of 2-6 options) or
  `text` (at most 4000 characters, optionally multi-line). All copy is plain text.
  `confirmation` may contain `{email}`. The shape is published as
  `schemas/plugins-yaml-ui-actions.schema.json`. Declaring actions requires an async
  subscription to `ui.action.submitted`. A bad action is dropped and logged, and blocks
  nothing else. Submissions are limited to 10 per user per action per hour.
- **Event `ui.action.submitted` v1** (async, **declarer-only**): `{submission_id,
  action, user_id, username, email, screen, values}`. `values` maps each field name to
  what the user entered (a choice's option value), validated against the declaration.
  `screen` is the Help topic key of the screen it was sent from, `sidebar`, or null.
  Only the plugin that declared the action receives it. Deduplicate on
  `submission_id`.
- **Declarer-only events:** a new delivery rule. A declarer-only event goes only to
  the plugin it concerns, whatever else subscribes.

## 1.1.0

Additions only. Plugins built for 1.0 keep working.

- **Event `user.hold.link_reissued` v1** (async, **owner-only**): the account owner
  asked, from the login screen, for a fresh link for one hold. `data` is `{user_id,
  username, email, hold, redeem_links: {hold: url}}`. Core has already minted the link
  and expired the previous one. Only the plugin whose `owns_holds` contains `hold`
  receives it. Subscribing to it requires a non-empty `owns_holds`.
- **Owner-only events:** a new delivery rule. An owner-only event goes only to the
  owner of the hold it names, whatever else subscribes.
- **Event `user.deleted` v1** (async): `{user_id, deleted_by}`. An account was deleted,
  so purge what you keep about it. No username or email is included.
- **Service API `DELETE /api/plugin/v1/users/{user_id}`**: deletes an account that
  holds one of the caller's holds, has never logged in, and has no Bifrost key. Returns
  200 `{user_id, deleted}`, 404, or 409 with `not_permitted`, `no_owned_hold`,
  `has_logged_in` or `provisioned`. It needs `may_delete_held_accounts: true` on the
  plugin's `plugins.yaml` entry (default false).

## 1.0.0

First published contract.

- **Envelope** `{event, version, delivery_id, occurred_at, data}`, signed with
  `X-Locol-Signature: v1=<hex HMAC-SHA256(secret, timestamp + "." + body)>`, plus
  `X-Locol-Event`, `X-Locol-Delivery`, `X-Locol-Timestamp` and
  `X-Locol-Contract-Version`.
- **Events:**
  - `user.registration.requested` v1 (sync), with `password` for opted-in plugins only
  - `user.registered` v1 (async), with `holds` and the recipient's own `redeem_links`
  - `user.hold.lifted` v1 (async), with `lifted_by` and `remaining_holds`
- **Decision response:** `allow` or `reject`, with `messages` and `holds`. Holds may be
  `redeemable` with `redeem_ttl_hours` (1–168).
- **Plugin service API** `/api/plugin/v1`:
  - list users holding a hold
  - get a user
  - place a hold
  - lift a hold
  - mint a fresh redeem link
- **Transport:** plain http allowed to Services in core's own namespace, https elsewhere.
