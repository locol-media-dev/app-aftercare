# Plugin contract changelog

Versions follow semver: minor releases only add, major releases change or remove.
Each entry names the core release it shipped in.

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
