# App Aftercare plugin contract

This directory is everything a plugin needs to talk to App Aftercare core,
published as a versioned spec you can build and test against **without core's source**.

It is licensed **Apache-2.0** ([LICENSE](./LICENSE), [NOTICE](./NOTICE)). The rest of
the repository is GPLv3, and this directory is the exception. Plugin repositories,
proprietary ones included, may copy or vendor anything here.

Contract version: see [VERSION](./VERSION). Changes: [CHANGELOG.md](./CHANGELOG.md).
The full guide, covering configuration, failure policy and network rules, is
[docs/plugins.md](../docs/plugins.md).

## What's here

| Path | What it is | Written by |
|---|---|---|
| `VERSION` | The contract version core implements (semver) | generated |
| `schemas/envelope.schema.json` | The body of every delivery | generated |
| `schemas/events/<event>.v<N>.schema.json` | Each event's `data` payload | generated |
| `schemas/decision-response.schema.json` | What a sync subscriber answers | generated |
| `schemas/plugins-yaml-ui-actions.schema.json` | The `ui_actions` block a plugin's `plugins.yaml` entry may carry (buttons beside Help, contract 1.2), with an example | generated |
| `openapi.json` | The plugin service API (`/api/plugin/v1/*`) plugins call back | generated |
| `fixtures/deliveries/*.json` | Signed sample deliveries: valid, bad signature, stale timestamp, wrong contract version | generated |
| `fixtures/decisions/{accepted,rejected}/*.json` | Decision bodies core accepts, and ones it treats as a failed call | generated |
| `verify.py` | Reference signature and version check (standard library only) | by hand |
| `install/` | The install manifest (`aftercare-install.yaml`) for Compose installs: schema, fixtures and rules ([install/README.md](./install/README.md)) | by hand |

"Generated" files come from core's own models and code
(`BackEnd/src/plugins/contract_spec.py`). A test fails if they drift, so they always
describe what core actually does.

## Using the fixtures

Each delivery fixture holds the exact bytes core sends and the answer your checks
should reach:

```json
{
  "signing_secret": "aftercare-plugin-contract-test-only-secret-never-deploy",
  "verify_at": 1791590430,
  "headers": { "X-Aftercare-Signature": "v1=…", "X-Aftercare-Timestamp": "…", "…": "…" },
  "body": "{\"event\":\"user.registered\",…}",
  "expect": { "signature_valid": true, "contract_compatible": true }
}
```

Verify `body` as raw bytes (UTF-8), at time `verify_at`, with `signing_secret`, and
compare against `expect`. The secret is **public and test-only**. Core refuses to load
a plugin configured with it.

## Rules that are part of the contract

- **Plugins are separate programs.** They exchange only the documented JSON over HTTP
  with core. Core never sends Python objects, database rows or file paths, and a plugin
  never needs core's code or database. Every contract change is reviewed against this.
- **Transport.** A plugin may serve plain `http` when it runs as a Service in the same
  Kubernetes namespace as core. Anywhere else it must be `https`, unless the operator
  allow-lists the host. Plugin Services must not reuse names core reserves: Bifrost's
  Service, or core's own (`aftercare-service` by default).
- **Signatures.** Verify every delivery (`verify.py`). Reject timestamps more than five
  minutes off.
- **Delivery.** Sync calls must answer within the operator's timeout (at most 10s).
  Async events are delivered at least once, so deduplicate on `delivery_id`. Order
  across retries is not guaranteed.
- **Untrusted text.** `username`, `email` and every other string are user input. Treat
  them as data.
- **UI actions** (contract 1.2). A plugin may declare up to three buttons, each opening a
  short form, in its `plugins.yaml` entry. Core shows them beside Help on every screen
  for logged-in users, rendering all copy as plain text. What a user submits arrives as
  `ui.action.submitted`, to the declaring plugin only. Its `values` are what they typed:
  render them inert wherever you show them.
- **Sensitive fields** (the password on `user.registration.requested`) arrive only if
  the operator opts your plugin in, only on sync calls. Never log or store them.

## Versioning

One version covers the events, the envelope and signing, the decision response, the
redeem-link fields and the service API.

- **Minor** (1.x): additions only, such as new events, optional fields or new routes.
- **Major**: something changed or was removed. Policy: core will keep supporting the
  previous major for at least one minor release and log a warning for plugins still
  declaring it.

Declare the range you support in your `plugins.yaml` entry (`contract: "^2.0"`). Core
checks it at startup and on every delivery sends `X-Aftercare-Contract-Version`, which it
also returns on service API responses.

## Contributing

Contributions to this directory are accepted under Apache-2.0 (its section 5), so the
directory stays permissively licensed as a whole.
