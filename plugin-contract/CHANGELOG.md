# Plugin contract changelog

Versions follow semver: minor releases only add, major releases change or remove.
Each entry names the core release it shipped in.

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
