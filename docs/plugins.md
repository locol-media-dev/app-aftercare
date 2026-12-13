# Plugins

How App Aftercare calls out to operator-configured plugins, and how they call back.
Written for two readers: the **operator** who deploys plugins, and the **plugin author**
who builds one, possibly in a separate, proprietary repository.

The published, Apache-2.0 contract a plugin builds against (schemas, OpenAPI, signed
fixtures, reference verifier) is in [`plugin-contract/`](../plugin-contract/). The
smallest working plugin is [`examples/plugins/echo/`](../examples/plugins/echo/).

> **Plugins are off unless `AFTERCARE_PLUGINS_ENABLED=true`.** The Compose (personal)
> install ships without it and behaves exactly as if this document did not exist.
> The cloud deployment uses plugins for sign-up policy. A personal install can add
> open-source plugins through a Compose override ([§16](#16-running-plugins-on-compose)).
> The first is an LLM provider ([§15](#15-llm-providers)). App scanners, which check
> the apps users describe in My Apps, are the second kind ([§17](#17-app-scanners)).


---

## Table of contents

1. [The short version](#1-the-short-version)
2. [The model](#2-the-model)
3. [Configuring plugins](#3-configuring-plugins)
4. [Events and the envelope](#4-events-and-the-envelope)
5. [Verifying a delivery](#5-verifying-a-delivery)
6. [Sync decisions](#6-sync-decisions)
7. [Async delivery](#7-async-delivery)
8. [Holds and redeem links](#8-holds-and-redeem-links)
9. [The plugin service API](#9-the-plugin-service-api)
10. [Network rules](#10-network-rules)
11. [Versioning and the licence boundary](#11-versioning-and-the-licence-boundary)
12. [Operating plugins](#12-operating-plugins)
13. [Where the code lives](#13-where-the-code-lives)
14. [What this protects against — and what it doesn't](#14-what-this-protects-against--and-what-it-doesnt)
15. [LLM providers](#15-llm-providers)
16. [Running plugins on Compose](#16-running-plugins-on-compose)
17. [App scanners](#17-app-scanners)

---

## 1. The short version

A plugin is a **separate HTTP service**. Core never loads plugin code: BackEnd can
reach every user's database file, so third-party code inside it would undo per-user
tenancy.

Core talks to plugins at named points in its lifecycle:

- **Sync decision hooks.** Before an action completes, core asks every subscribed
  plugin at once and obeys the answers. A plugin can **allow** the action, **reject**
  it with reasons, or allow it and place a **hold** on the account.
- **Async events.** After an action, core records the event durably and delivers it,
  at least once, even if the plugin was down.

Plugins call core back through a small, token-authenticated **service API** to list
held users, lift or place holds they own, and mint fresh redeem links.

Every delivery is HMAC-signed. Plugins are declared by the operator in one file, with
no UI and no per-user URLs. Nothing in core knows what a "waitlist" or "email
verification" is. It knows events, decisions, holds, redeem links and plugin clients.
Those three use cases are plugins:

| Use case | Sync answer to `user.registration.requested` | Afterwards |
|---|---|---|
| Password strength | `reject` + reasons, or `allow` | — |
| Email verification | `allow` + a *redeemable* hold | Receives `user.registered` with the redeem link, emails it |
| Waitlist | `allow` + a hold, or plain `allow` while there's room | Lifts holds through the service API, emails on `user.hold.lifted` |

## 2. The model

```
 Web register form ──▶ register_user()
                         1. built-in checks (fields, email syntax, username free)
                         2. SYNC user.registration.requested ──▶ plugins (concurrently)
                         3. one transaction: user + holds + redeem tokens + outbox rows
                         4. per-user database; Bifrost key only if no holds
 outbox loop ──────────▶ ASYNC user.registered ──────────────▶ plugins (retried)
 Web login ────────────▶ right password + holds → "not yet" + each hold's message
 Web /?redeem=… ───────▶ POST /api/holds/redeem → lift one hold → ASYNC user.hold.lifted
 plugin ───────────────▶ /api/plugin/v1/… (plugin token): list / place / lift / resend
```

- **Event:** a named point in core's lifecycle, with a versioned payload.
- **Decision:** a sync subscriber's answer.
- **Hold:** a named condition that keeps an existing account out until it's lifted. It
  is owned by one plugin, and an account can have several. `users.is_active` is
  untouched: it stays the hard on/off switch.
- **Redeem link:** a single-use URL, minted by core, that lifts one hold.
- **Plugin client:** a plugin calling the service API with its own token. It never has
  a user identity.

## 3. Configuring plugins

The operator declares every plugin in `plugins.yaml`, inside
`AFTERCARE_PLUGINS_CONFIG_LOCATION`. Secrets go in separate files under
`AFTERCARE_PLUGINS_SECRETS_LOCATION`. In k8s these are a ConfigMap and a Secret, both
mounted read-only ([deploy-k8s.md](./deploy-k8s.md), "Enabling plugins"). The file is
read once at startup, so changing it needs a rollout.

```yaml
plugins:
  - name: example-plugin                      # ^[a-z0-9-]+$, unique
    url: http://example-plugin:8080/hook      # see §10
    contract: "^2.0"                          # contract range it was built against (§11)
    signing_secret_file: example-plugin.signing   # outbound HMAC secret, ≥ 32 chars
    api_token_file: example-plugin.token          # optional: service API token, ≥ 32 chars
    owns_holds: [example_hold]                # holds it may place, lift, resend
    sensitive_fields: [password]              # optional; sync-only plugins only
    may_delete_held_accounts: false           # optional; see §9 (contract 1.1)
    subscriptions:
      - { event: user.registration.requested, mode: sync, timeout_seconds: 2, on_failure: deny }
```

| Key | Rules |
|---|---|
| `subscriptions[].mode` | `sync` or `async`, and the event must allow it (§4) |
| `timeout_seconds` | above 0, at most 10; default 3 |
| `on_failure` | sync only: `deny` (the default) or `allow` (§6) |
| `owns_holds` | `^[a-z0-9_]+$`; a hold may be owned by only one plugin |
| `sensitive_fields` | each must be carried by an event the plugin subscribes to; the plugin may have **no** async subscriptions |
| `may_delete_held_accounts` | `true` lets the plugin delete never-admitted accounts holding its holds (§9). Default `false`; needs `owns_holds` and `api_token_file` |
| `ui_actions` | optional: buttons beside Help, see [UI actions](#ui-actions) (contract 1.2). A bad action is dropped and logged; it blocks nothing |

Any problem is reported, and none crashes BackEnd:

- an unknown key, event or mode;
- a missing, short or shared secret, or the published test secret;
- a URL that breaks §10;
- an unsatisfied contract range;
- a missing `AFTERCARE_WEB_URL`.

Each problem is one `[ERROR] [PLUGINS]` line at startup. **Login keeps working, and
registration answers "Registration is temporarily unavailable"** until the file is
fixed. Skipping a plugin the operator expected to enforce policy would let through
sign-ups it should have stopped, so this fails closed. An empty `plugins: []` is valid.

A valid config logs one line per plugin, never secrets:

```
[PLUGINS] Plugin contract 1.0.0; 2 plugin(s) loaded from /plugins-config
[PLUGINS] example-plugin: user.registration.requested (sync, 2s, on_failure=deny); owns holds: example_hold
```

### UI actions

A plugin can add up to three buttons beside the ❓ Help button on every screen, and in
the sidebar under Help. Each one opens a short form in a dialog (contract 1.2,
CORE-20). Core draws everything, so the plugin needs no UI and no public URL. What the
user submits reaches the plugin as `ui.action.submitted` (§4), with the verified user
attached.

```yaml
    subscriptions:
      - { event: ui.action.submitted, mode: async, timeout_seconds: 10 }   # required
    ui_actions:
      - id: example_action              # ^[a-z0-9_]{1,32}$, unique within the plugin
        label: "📝 Example"            # the button, <= 24 characters
        title: "Tell us something"      # the dialog heading, <= 80
        intro: "One line above the fields."    # optional, <= 300
        note: "Small print below the fields."  # optional, <= 300
        confirmation: "Thanks — a copy is on its way to {email}."   # the toast, <= 120
        fields:                         # 1-5
          - { name: kind, type: choice, label: "Type", default: a,
              options: [{value: a, label: "A"}, {value: b, label: "B"}] }   # 2-6 options
          - { name: body, type: text, label: "Message", required: true,
              min_length: 10, max_length: 2000, multiline: true }           # <= 4000
```

- **Plain text only.** Every label and line is shown verbatim: one line, markdown
  escaped, never HTML. `{email}` in `confirmation` becomes the user's account email.
  It's the only placeholder.
- **Who sees them:** logged-in users only, on every screen whose title has a Help
  button. With plugins off, or no actions, nothing changes.
- **Validation** happens twice: in the dialog, and in core against the declaration
  (required, lengths, option values, no unknown fields). Values arrive trimmed. A choice
  arrives as its option `value`, not its label.
- **Limit:** 10 submissions per user per action per hour (`429` after that, shown as
  "You've sent several of these recently").
- **Delivery** is through the outbox: durable, retried, at least once. The user sees
  success once core has queued it, whether or not your plugin is up. Core keeps no other
  copy. A row that goes `dead` is gone after retention, so store what you need.
- The shape is published as `plugin-contract/schemas/plugins-yaml-ui-actions.schema.json`,
  with an example, so a plugin repo can validate its own snippet.

The routes behind it are ordinary user routes (`Depends(ensure_user_context)`):
`GET /api/v2/plugin-ui/actions` (what Web draws) and
`POST /api/v2/plugin-ui/actions/{plugin}/{action_id}` `{screen, values}` (→ `{success,
submission_id, message}`, `404` unknown, `422 {"detail": {"problems": [...]}}`). Errors are
`application/problem+json`: the same `detail`, plus `type`, `title`, `status` and a stable `code`.

### Environment

Every variable below is read by BackEnd only.

| Env var | Default | Purpose |
|---|---|---|
| `AFTERCARE_PLUGINS_ENABLED` | unset (off) | Master switch |
| `AFTERCARE_PLUGINS_CONFIG_LOCATION` | `./config/plugins` | Directory holding `plugins.yaml` |
| `AFTERCARE_PLUGINS_SECRETS_LOCATION` | `../keys/plugins` | Directory holding secret files |
| `AFTERCARE_WEB_URL` | *(required when on)* | Web's public origin, used in redeem links |
| `AFTERCARE_PLUGINS_SYNC_BUDGET_SECONDS` | `5` | Overall budget for one sync hook (max 9) |
| `AFTERCARE_PLUGINS_MAX_ATTEMPTS` | `8` | Async attempts before a delivery is dead |
| `AFTERCARE_PLUGINS_OUTBOX_RETENTION_DAYS` | `30` | How long delivered and dead rows are kept |
| `AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS` | *(empty)* | Extra hosts allowed over plain http (§10) |
| `AFTERCARE_POD_NAMESPACE` | *(downward API)* | Core's namespace, for the same-namespace rule |
| `AFTERCARE_CLUSTER_DOMAIN` | `cluster.local` | Cluster DNS suffix |
| `AFTERCARE_SELF_SERVICE_NAME` | `aftercare-service` | Core's own Service name (always refused) |

## 4. Events and the envelope

| Event | Modes | `data` |
|---|---|---|
| `user.registration.requested` v1 | sync | `username`, `email`, `password` (only for plugins with `sensitive_fields: [password]`) |
| `user.registered` v1 | async | `user_id`, `username`, `email`, `holds: [{name, owner}]`, `redeem_links: {hold: url}` (only the recipient's own holds) |
| `user.hold.lifted` v1 | async | `user_id`, `username`, `email`, `hold`, `lifted_by: plugin\|redemption\|operator`, `remaining_holds` |
| `user.deleted` v1 | async | `user_id`, `deleted_by`. An account was deleted: by a plugin (§9), or by its owner from 👤 Account, when `deleted_by` is `"self"` (contract 2.2). Purge what you keep about it. No username or email (contract 1.1) |
| `ui.action.submitted` v1 | async, **declarer-only** | `submission_id`, `action`, `user_id`, `username`, `email`, `screen`, `values: {field: text}`. A user sent a plugin's UI action form ([UI actions](#ui-actions)). Delivered only to the plugin that declared the action. **Carries what the user typed**, verbatim and untrusted (contract 1.2) |
| `app.scanner.configured` v1 | async, **to the owning app_scanner plugin** | `user_id`, `app_id`, `scanner`, `schedule`. Subscribed implicitly by `app_scanner` ([§17](#17-app-scanners), contract 1.4) |
| `app.scanner.removed` v1 | async, **to the owning app_scanner plugin** | `user_id`, `app_id`, `scanner` (contract 1.4) |
| `app.deleted` v1 | async, **to every app_scanner plugin** | `user_id`, `app_id` (contract 1.4) |
| `user.hold.link_reissued` v1 | async, **owner-only** | `user_id`, `username`, `email`, `hold`, `redeem_links: {hold: url}`. The account owner asked for a fresh link from the login screen. Delivered only to the plugin owning `hold`; core minted the link (contract 1.1) |
| `profile.saved` v1 | async | `user_id`, `version`. The business profile was saved (contract 2.2) |
| `stories.generated` v1 | async | `user_id`, `set_id`, `story_ids`. A new set of story ideas replaced the old one (contract 2.2) |
| `project.created` v1 | async | `user_id`, `project_id`, `question_set` (contract 2.2) |
| `ideas.generated` v1 | async | `user_id`, `project_id`, `idea_ids` (series order), `list_version`. The AI replaced a project's post ideas (contract 2.2) |
| `content.generated` v1 | async | `user_id`, `project_id`, `versions: [{idea_id, version_id, origin}]`. Once per drafting batch (each idea drafted) and once per revision (contract 2.2) |
| `content.saved` v1 | async | `user_id`, `project_id`, `idea_id`, `version_id`, `origin`. Text written by hand, or by an assistant, became an idea's newest version (contract 2.2) |

The six content events carry **ids only**: no survey answer, story, idea or draft text
travels. They come from REST and MCP alike. They're recorded just after the user's own
database commits (the outbox lives in the shared one, so the two can't share a
transaction), which means a crash in between can lose one; after that, delivery is the
usual at-least-once. Deduplicate on `delivery_id`.

Every delivery is a `POST` with this body (JSON Schemas in
[`plugin-contract/schemas/`](../plugin-contract/schemas/)):

```json
{
  "event": "user.registered",
  "version": 1,
  "delivery_id": "6f1c…",
  "occurred_at": "2026-10-10T12:00:00+00:00",
  "data": { "user_id": "…", "username": "alice", "email": "alice@example.com",
            "holds": [{"name": "example_hold", "owner": "example-plugin"}],
            "redeem_links": {"example_hold": "https://app.example.com/?redeem=…"} }
}
```

and these headers:

| Header | Value |
|---|---|
| `X-Aftercare-Event` | the event name |
| `X-Aftercare-Delivery` | the delivery id (one per recipient, stable across retries) |
| `X-Aftercare-Timestamp` | unix seconds |
| `X-Aftercare-Signature` | `v1=<hex HMAC-SHA256(signing_secret, timestamp + "." + raw_body)>` |
| `X-Aftercare-Contract-Version` | e.g. `1.0.0` |

Payloads carry ids, username and email: the minimum the first plugins need. **A
sensitive field is absent, not empty**, unless the plugin opted in, and it travels only
on sync calls, which are never persisted or logged. Every string is user input; treat
it as data. An event that carries user content must justify that in its own story.
`ui.action.submitted` does (CORE-21): its `values` are what the user typed into the
declaring plugin's own form, sent to that plugin alone and encrypted in the outbox.
Survey answers and drafts never travel.

Adding an event is a catalogue entry plus an emit call
([events.py](../BackEnd/src/plugins/events.py)). The registry, delivery client, hook
runner and outbox don't change.

## 5. Verifying a delivery

Copy [`plugin-contract/verify.py`](../plugin-contract/verify.py) (Apache-2.0, standard
library only):

```python
from verify import verify_delivery

body = await request.body()                       # raw bytes, before any JSON parsing
if not verify_delivery(SECRET, request.headers, body):
    return Response(status_code=401)
```

It checks the HMAC in constant time, refuses timestamps more than five minutes off (so
a captured delivery can't be replayed), and checks the contract major version. The
signed fixtures in `plugin-contract/fixtures/deliveries/` (valid, bad signature, stale
timestamp, wrong version) let a plugin's own tests prove this without running core.

## 6. Sync decisions

Core calls every sync subscriber of an event **concurrently** and waits for all of
them, up to `AFTERCARE_PLUGINS_SYNC_BUDGET_SECONDS`. Each answers with HTTP 2xx and JSON:

```json
{ "decision": "allow" | "reject",
  "messages": ["Password must be at least 12 characters"],
  "holds": [ { "name": "example_hold", "message": "Check your inbox to verify your email.",
               "redeemable": true, "redeem_ttl_hours": 48 } ] }
```

`messages` and `holds` are optional, and unknown keys are ignored.

- **Any `reject` rejects the action.** Every rejecting plugin's messages are returned
  together, so the person sees all their problems at once, and every hold, from any
  plugin, is discarded. Nothing is written.
- **Otherwise the action proceeds** with the union of the holds.
- **Failure:** a timeout, transport error, non-2xx, redirect, a body over 64 KB, or
  anything that isn't a decision. The subscription's `on_failure` decides what happens:
  - `deny` makes it a reject, and the person sees "Registration is temporarily
    unavailable. Please try again later." The plugin's name is logged, never shown.
  - `allow` counts it as allow with no holds.

  Choose `allow` deliberately: it means "if this plugin is down, let people in".
- **Ownership:** a hold the plugin doesn't own is dropped with an `[ERROR]`. The rest
  of the answer still counts.
- **Plain text:** each message is reduced to one line of at most 300 characters, with
  at most 10 messages and 10 holds per plugin. Web escapes it, so a plugin can't inject
  markdown, links or HTML.

The budget plus core's own registration work must stay under Web's 10s register
timeout (`application-architecture.md` §8). A plugin still running when the budget ends
counts as failed; the request doesn't wait for it.

Registration consults plugins **after** its own checks (non-empty fields, email
syntax, username free), so the password is never sent for a sign-up that would fail
anyway.

## 7. Async delivery

Emitting an async event writes one row per subscribed plugin to `plugin_outbox`, in the
**same transaction** as the action. No event goes out for a registration that never
happened, and none is lost for one that did. A background loop in BackEnd then
delivers due rows:

- **2xx** marks the row delivered.
- **Anything else** schedules a retry after 30s, 2m, 10m, 1h, then every 6h, up to
  `AFTERCARE_PLUGINS_MAX_ATTEMPTS`. After that the row is `dead` with an `[ERROR]`.
- **At least once.** A crash between your 2xx and core's bookkeeping resends the event
  after restart. The body and `delivery_id` are identical on every retry, so
  **deduplicate on `delivery_id`**.
- **Order:** rows for one plugin are attempted in creation order, but ordering across
  retries isn't guaranteed. Once a delivery to a plugin fails, its other rows wait for
  the next poll, so a plugin that is down isn't flooded.
- **Stored:** the envelope without sensitive fields, **encrypted at rest**
  (`db_crypto`), because it holds emails and possibly a redeem link. Delivered and dead
  rows are purged after the retention period.

## 8. Holds and redeem links

A hold keeps an account out until it's lifted. Holds are stored in the shared database
(`account_holds`):

- **Login:** a correct password on a held account returns the hold messages instead of
  a session. A wrong password or unknown user gets the same response as ever, so holds
  reveal nothing to someone guessing usernames.
- **Mid-session:** a hold placed after login refuses the next authenticated request
  with 403 `account_on_hold`. Web signs the person out and shows a notice. This check
  costs one indexed lookup per request, and only runs when plugins are enabled.
- **Bifrost:** a held account gets no virtual key at registration. Provisioning
  self-heals on its first request after the last hold is lifted.
- **Owner:** each hold is owned by one plugin, or by `operator`. A plugin can only act
  on holds it owns.

**Redeem links.** If a decision marks a hold `"redeemable": true`, core mints a token:
32 random bytes, of which only the SHA-256 is stored. It's single-use, expires after
`redeem_ttl_hours` (1–168, default 48), and minting a new one for the same hold
invalidates the old.

1. The URL `<AFTERCARE_WEB_URL>/?redeem=<token>` goes into `user.registered`, **only to the
   plugin that owns the hold**, which emails it.
2. Opening it, Web removes the token from the address bar and keeps it server-side.
   Only when the person presses **Continue** does it call the public
   `POST /api/holds/redeem`, rate-limited to 10/minute per IP. Mail scanners that open
   links in a JavaScript-capable sandbox don't press buttons, so they can't use up the
   link (CORE-16).
3. Core lifts that one hold and emits `user.hold.lifted` (`lifted_by: redemption`).
4. Web shows "Done — you can log in now", or what is still outstanding.

Unknown, expired and used tokens all get "This link is invalid or has expired.".
Redeeming never logs anyone in.

**Resending from the login screen (contract 1.1).** A correct-password login on an
account with a redeemable hold also returns a **hold session**: 32 random bytes, valid
15 minutes, only its hash stored. Web keeps it server-side and shows "Send the link
again". Pressing it calls the public `POST /api/holds/resend-link {hold_session, hold}`,
rate-limited to 5/minute per IP and 3 per account per day. Core then:

1. mints a fresh link with the hold's original TTL, which expires the old one;
2. sends `user.hold.link_reissued` only to the hold's owner;
3. shows "We've sent a new link to a•••@example.com".

It offers the button, and mints, only when the owning plugin subscribes to that event,
so a working link is never expired with nobody to send the new one
([resend.py](../BackEnd/src/plugins/resend.py)).

Because core mints and redeems the link, a plugin never holds anything that unlocks
accounts by itself, and it needs no public ingress.

## 9. The plugin service API

`Authorization: Bearer <contents of api_token_file>`. Every route returns 401 with a
missing or wrong token, or while plugins are disabled. A user's session token is not a
plugin token. Each plugin is rate-limited to 120 requests/minute. Responses carry
`X-Aftercare-Contract-Version`. OpenAPI: [`plugin-contract/openapi.json`](../plugin-contract/openapi.json).

| Route | Does |
|---|---|
| `GET /api/plugin/v1/holds/{hold}/users?limit=&cursor=` | Users holding `hold`, oldest first: `{users: [{user_id, username, email, created_at, held_since}], next_cursor}` |
| `GET /api/plugin/v1/users/{user_id}` | `{user_id, username, email, created_at, holds}` |
| `PUT /api/plugin/v1/users/{user_id}/holds/{hold}` `{message}` | Place a hold → `{changed}` |
| `DELETE /api/plugin/v1/users/{user_id}/holds/{hold}` | Lift it, emitting `user.hold.lifted` (`lifted_by: plugin`) → `{changed}` |
| `POST /api/plugin/v1/users/{user_id}/holds/{hold}/redeem-links` `{ttl_hours?}` | Fresh link, invalidating the old: `{url, ttl_hours}`; 404 if the user doesn't have the hold |
| `DELETE /api/plugin/v1/users/{user_id}` | Delete an account that never got in → `{user_id, deleted}`. Only with `may_delete_held_accounts: true`, only while the account holds one of the caller's holds, has never logged in, and has no Bifrost key; otherwise 409 `not_permitted` / `no_owned_hold` / `has_logged_in` / `provisioned`. Emits `user.deleted` and frees the username (contract 1.1) |

Acting on a hold the plugin doesn't own is a 403, and is logged. The API touches only
the shared `users` and `account_holds` tables: no survey answers, drafts, LLM config or
anything else from a per-user database.

These routes are for in-cluster callers (`http://aftercare-service:8000/api/plugin/v1/…`).
The cloud ingress routes `/api/plugin` to a Service with no endpoints
(`k8s/05-ingress.yaml`), so they're token-protected *and* not on the public edge.

## 10. Network rules

Every call to a plugin goes through one client
([delivery.py](../BackEnd/src/plugins/delivery.py)). URLs are checked once, at startup
([egress.py](../BackEnd/src/plugins/egress.py)):

- **Plain http to a Service in core's own namespace is allowed**, with no flag. That
  means `<svc>`, `<svc>.<ns>`, `<svc>.<ns>.svc` or `<svc>.<ns>.svc.<cluster-domain>`,
  where `<ns>` comes from `AFTERCARE_POD_NAMESPACE`. That traffic stays on the pod network,
  where Web→BackEnd and BackEnd→Bifrost already run over http, and deliveries are
  signed.
- **Anything else must be https**, unless its host is in
  `AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS`. With the namespace unset (Compose, local dev),
  nothing counts as same-namespace.
- **Always refused**, whatever the scheme or allow-list:
  - Bifrost's host (from `AFTERCARE_BIFROST_URL`), whose admin API needs no token by default
  - core's own Service
  - loopback, link-local (including `169.254.169.254`) and unspecified addresses, typed
    literally or resolved from a name

  sqlite-web, which listens without authentication on :8080 inside core's pod, is only
  reachable through those.
- **Redirects are never followed.** A 3xx is a failure.
- **Proxy env vars are ignored** for plugin calls.
- **Credentials in URLs are refused.**
- **Timeouts** are per subscription, at most 10s. **Responses over 64 KB** are a
  failure. **Logs** carry plugin, event, delivery id, outcome and elapsed time, never
  bodies or signatures.

For local development against the echo plugin, use your machine's LAN address plus
`AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS`, because loopback is refused
([examples/plugins/echo/README.md](../examples/plugins/echo/README.md)).

## 11. Versioning and the licence boundary

**One contract version** (`PLUGIN_CONTRACT_VERSION`, now `1.3.0`) covers the events, the
envelope and signing, decisions, redeem-link fields and the service API.

- A **minor** version only adds things.
- A **major** version changes or removes something. The policy for when one comes:
  core keeps the previous major working for at least one minor release and logs a
  startup `[WARN]` for plugins still declaring it. There is no previous major yet, so
  nothing implements this today.

Each `plugins.yaml` entry declares `contract: "^2.0"` (`^`, `~`, exact, or comparators
such as `>=2.0, <3.0`). A range core doesn't satisfy is a config error. Every delivery
and every service API response carries `X-Aftercare-Contract-Version`.

**The licence boundary.** Core is GPLv3. Plugins are separate programs, in separate
repositories, and may be proprietary. That rests on keeping them at arm's length:

- out-of-process;
- talking only the documented JSON over HTTP;
- no imports from core, no copied core code, no access to core's databases or files.

`plugin-contract/` and `examples/plugins/` are licensed Apache-2.0, so plugin repos can
vendor the fixtures and start from the echo plugin. The core repo contains no
names, config or behaviour specific to any real plugin. Every future contract change
is reviewed against this rule. These are engineering recommendations, not legal
advice: confirm the licensing approach with counsel.

`plugin-contract/` is generated from core's models
(`scripts/generate_plugin_contract.py`), and a test fails if it drifts. Its CHANGELOG is
part of every release ([release.md](./release.md)).

## 12. Operating plugins

- **Startup:** `[PLUGINS]` lines list what loaded. `[ERROR] [PLUGINS]` lines mean
  registration is refused until they're fixed.
- **Each delivery:** one line,
  `[PLUGINS] delivery plugin=… event=… delivery=… outcome=… status=… elapsed_ms=…`.
  Each sync hook adds one summary line.
- **Stuck or dead deliveries:**
  ```bash
  ./scripts/plugin-outbox.sh list                  # dead rows (default)
  ./scripts/plugin-outbox.sh list --status pending
  ./scripts/plugin-outbox.sh requeue 12 13         # once the plugin is healthy
  # in k8s:
  kubectl -n aftercare exec deploy/aftercare -- python3 /app/scripts/plugin_outbox.py list
  ```
  It never prints envelopes. Dead rows are purged after the retention period, so that's
  the window to requeue.
- **Rotating a secret or token:** replace the file in the Secret and roll out. A
  signing-secret change needs the plugin updated in step.
- **Lifting a hold by hand:** delete its row from `account_holds` (sqlite-web via
  port-forward). That emits no event; use the service API if the plugin must hear about
  it.

## 13. Where the code lives

| Concern | File |
|---|---|
| Flag | [plugins/\_\_init\_\_.py](../BackEnd/src/plugins/__init__.py) |
| Config loading and validation | [plugins/registry.py](../BackEnd/src/plugins/registry.py) |
| URL rules | [plugins/egress.py](../BackEnd/src/plugins/egress.py) |
| Outbound client | [plugins/delivery.py](../BackEnd/src/plugins/delivery.py) |
| Event catalogue, envelope | [plugins/events.py](../BackEnd/src/plugins/events.py) |
| Signing | [plugins/signing.py](../BackEnd/src/plugins/signing.py) |
| Sync hooks | [plugins/hooks.py](../BackEnd/src/plugins/hooks.py) |
| Outbox and delivery loop | [plugins/outbox.py](../BackEnd/src/plugins/outbox.py) |
| Redeem links | [plugins/redemption.py](../BackEnd/src/plugins/redemption.py) |
| Service API | [plugins/service_api.py](../BackEnd/src/plugins/service_api.py) |
| Contract version, range check | [plugins/contract.py](../BackEnd/src/plugins/contract.py) |
| Published spec generator | [plugins/contract_spec.py](../BackEnd/src/plugins/contract_spec.py) |
| LLM providers: status, generation, automatic default | [plugins/llm_provider.py](../BackEnd/src/plugins/llm_provider.py), [llm_selection.py](../BackEnd/src/llm_selection.py), [llm.py](../BackEnd/src/llm.py), [Web configManager.py](../Web/src/aftercare-lib/configManager.py) |
| UI actions: declaring, validating, submitting | [plugins/ui_actions.py](../BackEnd/src/plugins/ui_actions.py), [plugins/ui_submissions.py](../BackEnd/src/plugins/ui_submissions.py), [Web pluginActions.py](../Web/src/aftercare-lib/pluginActions.py) |
| Holds | [holds.py](../BackEnd/src/holds.py) |
| Shared tables | [shared_db.py](../BackEnd/src/shared_db.py) |
| Registration pipeline | [user_management.py](../BackEnd/src/user_management.py) |
| Web display and 403 handling | [Web/src/main.py](../Web/src/main.py), [apiClient.py](../Web/src/aftercare-lib/apiClient.py), [plainText.py](../Web/src/aftercare-lib/plainText.py) |
| Tests | `BackEnd/tests/test_plugin_*.py`, `test_hooks.py`, `test_outbox.py`, `test_redemption.py`, `test_service_api.py`, `test_ui_actions.py`, … |

## 14. What this protects against — and what it doesn't

**Protects against:**

- **A slow or broken plugin hanging requests.** Per-call timeouts, an overall sync
  budget and size caps bound it, and `on_failure` decides the outcome explicitly.
- **A plugin outage losing events.** The outbox is durable and retried.
- **Forged or replayed deliveries**, for plugins that verify: HMAC over a timestamp
  with a five-minute window.
- **A misconfigured URL reaching internal services.** Bifrost, core and loopback/metadata
  addresses are refused, and redirects are never followed.
- **One plugin unlocking another's accounts.** Holds are owned, and redeem links go
  only to their owner.
- **A plugin deleting real users.** Deletion is opt-in per plugin and limited to
  accounts that hold that plugin's hold, have never logged in, and have no Bifrost key
  ([accounts.py](../BackEnd/src/accounts.py)). The checks and the deletion share one
  transaction.
- **A plugin reading user content.** The service API touches shared account tables
  only. The exception is deliberate: an LLM provider receives the prompts it is asked
  to write from (§15), and only for users whose chosen LLM it is.
- **Plugin text injecting markup.** It's cleaned in core and escaped in Web.
- **Enumeration through holds.** Hold messages appear only after a correct password,
  and every redeem failure gets one message.
- **A broken config silently skipping policy.** Registration fails closed.

**Doesn't protect against:**

- **Plugins receive emails** and, if opted in, passwords. Choose plugins you trust with
  that. Passwords are never stored or logged by core, but a plugin can do what it likes
  with what it receives.
- **Same-namespace plain http is not confidential** against anything that can observe
  pod traffic. That matters most for opted-in passwords. There is no NetworkPolicy
  (`security-management.md` §11).
- **DNS is checked once, at startup.** A name that later resolves to an internal
  address (DNS rebinding) isn't caught. That's acceptable for operator-configured URLs.
- **Redeem tokens appear in ingress access logs**, because they travel in a query
  string. They're single-use, short-lived and stored only as hashes.
- **The outbox, rate limits and the delivery loop assume one replica.** Rows are
  claimed with a guard, but crash recovery would be wrong with two pods
  (`application-architecture.md` §11).
- **A plugin that never verifies signatures** can be fed forged events by anything that
  can reach it. Verification is the plugin's job.

## 15. LLM providers

Contract 1.3. A plugin can **write text** for users, instead of an LLM API that core
calls with a key. What sits behind it is the plugin's business: a vendor's
command-line tool signed in to the owner's subscription, a local model, anything. Core
knows only the contract. The first one is the open-source Claude Code plugin
(`app-aftercare-plugins-open-source/claude-code`). The [echo plugin](../examples/plugins/echo/)
has a toy provider for trying it out.

### Declaring one

```yaml
plugins:
  - name: example-provider
    url: http://example-provider:8080/hook
    contract: "^2.0"
    signing_secret_file: example-provider.signing
    llm_provider:
      timeout_seconds: 170       # the llm.generate deadline
      default_when_ready: true   # may become users' default LLM
```

| Key | Rules |
|---|---|
| `llm_provider.timeout_seconds` | above 0, at most `AFTERCARE_LLM_REQUEST_TIMEOUT` less 10 (170 by default); default 120. Web gives up at `AFTERCARE_LLM_REQUEST_TIMEOUT`, so the provider has to give up first |
| `llm_provider.default_when_ready` | `true`: a user who hasn't chosen an LLM gets this provider while it answers ready and accepts them. Default `false` |
| `subscriptions` | may be left out: a provider-only plugin listens to no events |

Mistakes block registration, like any config error (§3).

### The two calls

Core *sends* these. They're not events: they can't be subscribed to, they're sync
only, and they're never stored in the outbox or logged. Each is the usual envelope,
signed and verified exactly like a delivery (§4, §5).

| Call | `data` | Answer (HTTP 2xx, JSON) |
|---|---|---|
| `llm.status` v1, 3 s | `user_id`, `username` | `{ready, accepts_user, models: [{id, label}], message?}`. Cached for 30 s per user |
| `llm.generate` v1, `timeout_seconds` | `user_id`, `username`, `request_id`, `model`, `system`, `prompt`, `max_output_chars` | `{text}` or `{error: {code, message?}}`. Up to 512 KB |

- **`accepts_user`** is how a provider stays one person's. A subscription belongs to
  one owner, so a provider can turn other accounts away. They're simply not offered it.
- **Error codes:**
  - `not_ready`, `not_allowed` and `usage_limit` show the provider's `message` (cleaned
    to one line) to the person. That's where "sign in again" goes;
  - `timeout` and `failed` show core's own generic text, because a provider might put
    a tool's raw error there.
- **Nothing is retried.** A usage limit resets in hours, and a retry would spend the
  allowance twice.
- **`llm.generate` carries user content.** The prompt holds survey answers and drafts.
  Writing from them is the call's purpose, it goes only to the provider of the user's
  chosen LLM, and core neither stores nor logs it. A provider must do the same.

Schemas: `schemas/events/llm.*.v1.schema.json`, `schemas/llm-*-answer.schema.json` and
`schemas/plugins-yaml-llm-provider.schema.json`. Fixtures: `fixtures/llm/`.

### How users see it

- **Config Manager → 🤖 LLMs** gets a **Provided by plugins** section, which lists each
  model the provider offers that user, with **✅ Use for generation**. These aren't
  rows in the user's `llms` table: there's nothing to seed, edit or delete. A model's
  id is `plugin:<plugin>/<model>`, and that's what `user_settings.pipeline_llm_id` and
  a draft version's `llm_id` hold when it's used.
- **The LLM in use** is resolved in this order (`llm_selection.py`):
  1. the user's own choice;
  2. the first `default_when_ready` provider that's ready and accepts them, using its
     first model;
  3. `default`.

  The automatic default isn't stored, so it follows readiness both ways. When it can't
  apply, Config Manager shows the provider's message and which LLM is in use instead.
- **A chosen provider LLM stays chosen while the provider isn't ready.** Generation then
  says why, rather than quietly switching models. If the provider is no longer
  declared, the choice counts as deleted (CORE-23's message).
- **The Content Editor's LLM dropdown** lists usable provider models after the user's
  own rows.

## 16. Running plugins on Compose

A personal install runs plugins through a **Compose override** that the plugin ships.
Core's `docker-compose.yml` stays as it is. The override adds the plugin's service and,
on core's service:

```yaml
services:
  aftercare:
    environment:
      AFTERCARE_PLUGINS_ENABLED: "true"
      AFTERCARE_PLUGINS_CONFIG_LOCATION: /plugins-config
      AFTERCARE_PLUGINS_SECRETS_LOCATION: /plugins-secrets
      AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS: example-provider   # the plugin's service name
    volumes:
      - ./plugins/example-provider/compose/plugins-config:/plugins-config:ro
      - ./data/plugins-secrets:/plugins-secrets:ro
```

To pick it up without typing `-f`, add it to `COMPOSE_FILE` in `.env`:
`COMPOSE_FILE=docker-compose.yml:plugins/example-provider/compose/docker-compose.example.yml`.
On Windows, use `;` as the separator, or set `COMPOSE_PATH_SEPARATOR=:`.

**The installer does all of this** for a plugin folder that carries an install manifest,
`aftercare-install.yaml` (CORE-66, CORE-67;
[plugin-contract/install/](../plugin-contract/install/README.md)).
- Put the folder in the package's `plugins/` and run `install.ps1` / `install.sh`.
- It adds each chosen plugin's override to `COMPOSE_FILE` (with
  `COMPOSE_PATH_SEPARATOR=:`).
- It merges every chosen plugin's entry into `data/plugins-config/plugins.yaml`.
- It writes `data/docker-compose.plugins.yml`, last in `COMPOSE_FILE`. That file mounts
  the merged config at `/plugins-config` and names every plugin's service in
  `AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS`. Being last, it replaces each plugin's own
  single-entry mount and host list. This is the "one file" rule below, done for you.
- It builds or pulls the plugin's images and runs its `after_start` script once the
  stack is healthy.

Core's installer names no plugin. It finds them by that file name.

- **Plain http needs naming.** Compose has no namespace, so nothing counts as
  same-namespace (§10). `AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS` must name the plugin's service.
  Loopback is still refused.
- **The plugin's service shouldn't publish a port.** Core reaches it over the Compose
  network.
- **`AFTERCARE_WEB_URL` is required** while plugins are on. Core's compose file already
  sets it.
- **A broken `plugins.yaml` blocks registration** (§3). Login keeps working, and fixing
  the file then `docker compose up -d` recovers.
- **One file.** Core reads exactly one `plugins.yaml`. To run two plugins, merge their
  entries into one file, and point `AFTERCARE_PLUGINS_CONFIG_LOCATION` at it.
- **Removing the override** (taking it out of `COMPOSE_FILE`) returns core to exactly
  how it was. A provider LLM someone had chosen then counts as deleted, and `default`
  is used.

---

## 17. App scanners

Contract 1.4 (CORE-57, CORE-58). A plugin declared with `app_scanner: {}` offers
**scanners** for the apps users describe in **🧩 My Apps** (CORE-56). Core knows
*apps*, *scanners*, *runs* and *findings*, and nothing about any real scanner: a guard
test (`tests/test_no_scanner_names.py`) fails if core's code names one. With no
`app_scanner` plugin there is no My Apps page and no extra call.

```yaml
plugins:
  - name: example-scanner
    url: http://example-scanner:8080/hook
    contract: "^2.0"
    signing_secret_file: example-scanner.signing
    api_token_file: example-scanner.token     # required: results come back through §9
    app_scanner: {}                           # no keys yet
```

An app_scanner plugin may leave `subscriptions` out. It receives `app.scanner.configured`,
`app.scanner.removed` and `app.deleted` automatically, each only for its own scanners;
subscribing to them by hand is a config error.

### The calls

| Call | Timeout | `data` | Answer |
|---|---|---|---|
| `scanner.catalogue` v1 | 3 s, 256 KB | `user_id` | `{scanners: [{id, name, category, summary, explanation, not_checked, needs, questions, defaults, ready, message}]}`. Cached 5 minutes per user |
| `scan.requested` v1 | 3 s | `run_id`, `user_id`, `app_id`, `scanner`, `trigger`, `target`, `options` | `{accepted: true}` or `{accepted: false, code: busy\|target_not_allowed\|not_ready\|invalid, message}` |
| `scanner.folders` v1 (2.1) | 3 s, 256 KB | `user_id`, `path` (absent: the roots) | `{folders: [{name, path}], parent, truncated, message}`. Not cached |

- **📁 Browse… (CORE-70).** Core can't see the owner's disk, so the App survey's folder
  finder asks the plugins that can. With no `path`, list the folders you allow code
  scans in. With a `path`, list the folders directly inside it, and only if it's inside
  one of those. Folders only, never files, and never anything outside your allowed
  folders. Core asks every app_scanner plugin. It merges their roots, and for a path
  it uses the first plugin that lists it. It drops any `path` the App survey wouldn't
  accept. A plugin that doesn't know the call (contract 2.0) is skipped. If none answers, Web says to type the path instead.

- **A scanner's questions** use core's question-set format (`text_input`, `selectbox`,
  `multiselect`, `conditional_on`), and Web renders them under the scanner's tick box.
  `needs` (`code`, `url`) decides whether a scanner can be ticked for an app.
- **`target` is built per run** from the app's saved App survey: `code` (a local folder
  path, as typed, or a public git URL), `urls.local`, `urls.public`, `app_kind`,
  `api_spec_url`, `owner_confirmed`. It's the one place a folder path or an app's
  address leaves core, it goes only to the scanner's own plugin, and core doesn't log
  it. A changed folder applies to the next run.
- **Scans are asynchronous.** Answer `scan.requested` at once, then report:
  `PUT /api/plugin/v1/scans/{run_id}/status` (`running`, `skipped`, `failed`,
  `cancelled`) and `PUT /api/plugin/v1/scans/{run_id}/result` (`summary`, up to 500
  `findings`, `truncated`, `scanner_version`, and an optional one-line `message`
  shown with the result). A run is `failed` "No word from the
  scanner" if nothing finishes it within 2 hours. Core marks it within about five
  minutes of that limit (a background job on the outbox loop), or straight away when
  the user starts another run of the app. Reading a run never changes it. A report on
  a run that's already been failed this way gets a 409.
- **Scheduled scans start on the plugin's side.** Core stores the schedule but has no
  timer. When one is due, `POST /api/plugin/v1/users/{user_id}/apps/{app_id}/scanners/{scanner}/scans`
  returns `{run_id, target, options}` with the current target, or 404 `not_scheduled`
  (drop the timer). `GET /api/plugin/v1/app-scanner/schedules` lists every schedule
  that isn't Off, to rebuild timers after a restart.

### Findings

`{severity: critical|high|medium|low|info, title ≤200, location ≤500, rule_id ≤100,
fix ≤1000, reference_url (https only)}`. **Never a secret value, a code snippet or
response content**: titles and locations already quote the scanned repo or site, and
that is enough. Core fingerprints each finding (scanner, rule id, and the location
without its line number or query string), merges duplicates as "(n places)", marks
the ones that weren't in the previous successful run 🆕, and keeps the last 20 runs per
app and scanner. What happened uses the same match to tell the owner what's new, still
there and no longer reported since the last run (CORE-71), so keep `rule_id` and the
file part of `location` stable between versions of your scanner: a renamed rule reads
as a new problem.

### Progress, output and plain words (contract 1.5)

The people reading a run aren't technical (CORE-62, CORE-64). Contract 1.5 lets a plugin
say what's happening while a scan runs, and pass on what its scanner printed:

- **Steps.** Report `running` again with `step`, a short plain label ("Downloading the
  checks (first time only)", "Scanning"), at each stage. A new label starts a timeline
  entry (core keeps 20). `progress` (0–100) fills a bar for the current step: send it
  only when the scanner can really tell. A repeated `running` doesn't move the status.
- **Output.** `output`, on the status and the result calls, is the scanner's console
  output so far, as plain text, and each call replaces what's stored. Core keeps the
  last 64 KB, strips control characters, and shows it under **Technical details**.
  More than 1 MB in one call is a 422. Send at most one status call every 5 s per
  running scan.
- **Mask secrets before sending output.** The findings rule (no secret values, no code
  snippets) covers output too. Core masks common key shapes again
  (`BackEnd/config/default/scan_output_masks.yaml`) as a backstop only. Drop lines that
  repeat findings with extracted values, as the Nuclei plugin does.
- **Plain words.** `message` on a `failed` status, or on a result, is read by people who
  aren't technical. Say what went wrong ("Nuclei had no checks to run: downloading them
  failed"), or what was checked ("Checked 1 lockfile, 1 config file and the code for
  secrets"), never "exit code 1".
- **What core does with it.** The app page's row shows the step, elapsed time and bar.
  Opening a finished run shows **What happened**: the user's own AI model reads the
  catalogue text, the run's message, steps and counts, up to 50 findings (file names
  only) and the last 8 KB of output. Core replaces the app's folder path and addresses
  with placeholders before the call (CORE-63). So write `summary`, `explanation` and
  `not_checked` for people: they're part of that prompt. The reading ends with
  **Paste into your AI agent to fix**, an instruction the owner copies into their
  coding agent (CORE-69). It's built from each finding's title, rule, file and line and
  `fix` text, so make `fix` say what to change, not just what's wrong.
- **A 1.4 plugin** sends none of these fields, and its runs look as they always did.

### What this changes in the boundary

- **The first per-user writes from a plugin.** A report names a run id; the shared
  `scan_run_index` says whose run it is and which plugin it was issued to; that user
  is pinned for the call (CORE-45) and only that run's rows change. Another plugin's
  run is a 404.
- **Findings are doubly untrusted** (a plugin's output, quoting a scanned repo or
  site). Core caps them, Web shows them as plain text, and a reference is a link only
  when it's https.
- **The scanners themselves** (what runs, where, with which mounts and network) are the
  plugin's responsibility. The open-source scanner plugins for Compose run each scan in
  its own container; see their README.

