# Plugin contract changelog

Versions follow semver: minor releases only add, major releases change or remove.
Each entry names the core release it shipped in.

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
