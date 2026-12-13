# Echo: reference plugin

The smallest plugin that does everything the [plugin contract](../../../plugin-contract/)
requires. Use it to try plugins against a local core, or as the starting point for a
real plugin. It is licensed **Apache-2.0** ([LICENSE](./LICENSE)), so a proprietary
plugin repository may copy it.

It:

- verifies each delivery's signature, timestamp and contract version
  ([verify.py](./verify.py), a verbatim copy of `plugin-contract/verify.py`);
- deduplicates async deliveries on `delivery_id`;
- logs every event, with a password, if one was sent, redacted;
- answers `user.registration.requested` with allow, reject or a hold, depending on
  `ECHO_MODE`;
- **prints redeem links**, so you can walk email verification with no email sender;
- is a **toy LLM provider** (contract 1.3): `llm.status` answers ready with one model,
  and `llm.generate` echoes the end of the prompt back reversed, so you can see a
  provider in Config Manager and drive generation with no model at all.

It imports nothing from core. A plugin must not: it is a separate program that talks
to core only through the documented JSON over HTTP.

## Run it

```bash
openssl rand -hex 32 > echo.signing        # any secret of 32+ characters
ECHO_SIGNING_SECRET_FILE=./echo.signing ECHO_MODE=hold \
  uv run uvicorn app:app --host 0.0.0.0 --port 8090
```

| Variable | Default | Meaning |
|---|---|---|
| `ECHO_SIGNING_SECRET_FILE` | *(required)* | File holding the signing secret, the same file core reads |
| `ECHO_MODE` | `allow` | `allow`, `reject` or `hold` |
| `ECHO_HOLD_NAME` | `example_hold` | Hold placed in `hold` mode. Must be in the plugin's `owns_holds` |
| `ECHO_HOLD_MESSAGE` | *(a hint)* | Shown to the person on sign-up and login |
| `ECHO_REDEEMABLE` | `true` | Ask core to mint a redeem link for the hold |
| `ECHO_REJECT_MESSAGE` | *(a sentence)* | The reason shown in `reject` mode |
| `ECHO_LLM_READY` | `true` | `false`: answer `llm.status` as not ready, with a message |

## Point a local core at it

Core refuses loopback addresses (`localhost`, `127.0.0.1`) as plugin URLs, even in
development: they would also reach sqlite-web and core itself. Use your machine's LAN
address instead and allow plain http to it:

```bash
# BackEnd environment
AFTERCARE_PLUGINS_ENABLED=true
AFTERCARE_PLUGINS_CONFIG_LOCATION=./config/plugins     # holds plugins.yaml
AFTERCARE_PLUGINS_SECRETS_LOCATION=../keys/plugins     # holds echo.signing
AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS=192.168.1.20        # your LAN IP
AFTERCARE_WEB_URL=http://localhost:8501
```

```yaml
# plugins.yaml
plugins:
  - name: echo
    url: http://192.168.1.20:8090/hook
    contract: "^2.0"
    signing_secret_file: echo.signing
    owns_holds: [example_hold]
    subscriptions:
      - { event: user.registration.requested, mode: sync, timeout_seconds: 2, on_failure: deny }
      - { event: user.registered, mode: async }
      - { event: user.hold.lifted, mode: async }
      - { event: user.hold.link_reissued, mode: async }   # "Send the link again" (contract 1.1)
      - { event: ui.action.submitted, mode: async }       # the button below (contract 1.2)
      - { event: content.generated, mode: async }         # drafts written, ids only (contract 2.2)
      - { event: content.saved, mode: async }             # profile.saved, stories.generated,
                                                          # project.created, ideas.generated too
    ui_actions:                                           # optional: a button beside Help
      - id: echo_note
        label: "📝 Echo"
        title: "Send the echo plugin a note"
        confirmation: "Sent — check the echo log."
        fields:
          - { name: note, type: text, label: "Note", required: true, max_length: 200 }
    llm_provider:                                         # optional: the toy provider (contract 1.3)
      timeout_seconds: 30
      default_when_ready: true
```

Set `contract: "^2.0"` when you declare `llm_provider`.

Then register in the Web app:

- `ECHO_MODE=reject` shows the reason under "Registration was not completed".
- `ECHO_MODE=hold` creates a held account. Logging in shows the hold message. The
  echo log prints the redeem link; open it and log in.
- Logged in, a **📝 Echo** button sits beside ❓ Help. Sending its note prints a
  `ui.action.submitted` delivery in the echo log.
- With `llm_provider` declared, **Config Manager → 🤖 LLMs** shows *Echo (reverses your
  prompt) (in use, provided automatically)* under **Provided by plugins**. Generated
  drafts are the end of the prompt, reversed. `ECHO_LLM_READY=false` shows the fallback
  to App Aftercare Default and the provider's message.

## Test it

```bash
uv run pytest
```

The tests replay the signed fixtures in `plugin-contract/fixtures/`, with no core
running.
