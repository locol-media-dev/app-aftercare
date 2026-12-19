# Running App Aftercare with Docker Compose

This is the shortest path to a running install: one container on one host, started from a
release download, with no clone and no toolchain. It suits a personal install, a team of
a few people behind a VPN or a reverse proxy, and trying the app out.

For a developer setup with the native Python toolchain see
[deploy-local.md](./deploy-local.md); for a multi-user production deployment with TLS,
Secrets and persistent volumes see [deploy-k8s.md](./deploy-k8s.md). All three run the
same code — the compose path runs the *same image* as Kubernetes
([release.md](./release.md)).

## 1. What you get

One container, three processes under supervisord, exactly as in
[application-architecture.md](./application-architecture.md):

| Process | Container port | Published by compose |
|---|---|---|
| Web (Streamlit) — the UI | 8501 | yes → `http://localhost:8501` |
| BackEnd (FastAPI) — API, Content Editor at `/www` (docs at `/docs` only with `AFTERCARE_API_DOCS_ENABLED=true`) | 8000 | yes → `http://localhost:8000` |
| sqlite-web — database admin UI | 8080 | **no** — see [§7](#7-why-sqlite-web-is-not-published) |

**Plugins are optional.** Core's own compose file runs none and leaves
`AFTERCARE_PLUGINS_ENABLED` unset. The "with plugins" download (§2) adds open-source
plugins, each as a Compose override the installer merges in
([plugins.md §16](./plugins.md#16-running-plugins-on-compose)): the security checks
behind **🧩 My Apps** (their own containers, pulled) and the Claude Code LLM provider
(built on your computer). Without them the app is exactly as described here.

Both published ports are needed. The Content Editor runs in your browser and calls the
BackEnd directly, so `:8000` is not an internal detail — see
[content-editor-flow.md](./content-editor-flow.md).

State lives in two bind-mounted directories next to the compose file, not in the
container:

```
data/
  keys/   private_key.pem, public_key.pem, enc_private_key.pem, enc_public_key.pem
          db_encryption.key
  db/     persistent_data.sqlite      accounts
          users/<user_id>.sqlite      one database per account
```

## 2. Get the package

There are two downloads. Each is a small archive, not source code, and every image it
names is built by GitHub and pinned to that release:

| Archive | Released by | Holds |
|---|---|---|
| `app-aftercare-<X.Y.Z>-plugins-<X.Y.Z>.{zip,tar.gz}` (recommended) | the plugins repository ([locol-media/app-aftercare-plugins-open-source](https://github.com/locol-media/app-aftercare-plugins-open-source/releases)) | core's archive below, unchanged, plus `plugins/`: the security checks (pinned to `ghcr.io/locol-media/app-aftercare-plugins-open-source/app-scanner:<X.Y.Z>`) and Claude Code |
| `app-aftercare-<X.Y.Z>.{zip,tar.gz}` | this repository, by [`publish-container.yml`](../.github/workflows/publish-container.yml) from [`deploy/compose/`](../deploy/compose) | `docker-compose.yml`, `.env.example`, a quickstart `README.md`, `install.ps1` / `install.sh`, the licence files, and the two empty `data/` directories |

Publishing a core release asks the plugins repository to build its archive on the same
version ([release.md](./release.md)), so both appear together. From a server:

```bash
gh release download --repo locol-media/app-aftercare-plugins-open-source --pattern 'app-aftercare-*.tar.gz'
tar -xzf app-aftercare-*-plugins-*.tar.gz
cd app-aftercare-*-plugins-*/
```

(For core alone: `--repo locol-media/app-aftercare`, and the archive without `-plugins-`.)

**The compose files in the archives are pinned to that release's images** (`:X.Y.Z`, not
`:latest`), so the download is reproducible — the workflows fail rather than ship a
floating tag. The copy in the repository is not pinned: it tracks
`${AFTERCARE_IMAGE_TAG:-latest}`, which is what you want from a clone.

Running from a clone works too, and is the same two commands:

```bash
cd deploy/compose
docker compose up -d
```

## 3. Start it

Run the installer in the package folder:
- Windows: `powershell -ExecutionPolicy Bypass -File install.ps1`;
- Linux, Mac: `bash install.sh`.

Or, for core alone, do it by hand:

```bash
docker compose up -d
docker compose logs -f
```

**What the installer does** (CORE-66):
1. It checks Docker and Compose.
2. It writes `.env`: the two ports, and the three URLs, from a "used from another
   computer?" question.
3. For each `plugins/<folder>/aftercare-install.yaml`
   ([plugin-contract/install/](../plugin-contract/install/README.md)):
   - it asks whether to install the plugin, then asks the plugin's own questions;
   - it adds the plugin's override to `COMPOSE_FILE`;
   - it writes the merged `data/plugins-config/plugins.yaml` and
     `data/docker-compose.plugins.yml` ([plugins.md §16](./plugins.md#16-running-plugins-on-compose)).
4. It pulls the image, builds plugin images that must be built locally, runs
   `docker compose up -d --remove-orphans`, and waits for `healthy`.
5. It runs each plugin's `after_start` script (a sign-in, for example) and prints a
   summary.

Points to know:
- **The YAML work runs in this release's own image** (`scripts/compose_install.py`), so
  the host needs nothing but Docker.
- **A re-run is a refresh.** Answers are read back from `.env`; `-Reconfigure` /
  `--reconfigure` asks again. It never deletes anything in `data/`; it rewrites only
  the two generated files. `-Yes` / `--yes` runs unattended, `-LocalImages` /
  `--local-images` skips pulls, and `-Plugins a,b` / `-NoPlugins` choose plugins.

Then open `http://localhost:8501`, register an account, and choose a model in
**⚙️ Config Manager → 🤖 LLMs**. A new account here comes with ready-to-fill example
rows (`BackEnd/config/personal/llms/examples.yaml`, seeded because the compose file
sets `AFTERCARE_CONFIG_PROFILE=personal`):

| Row | What it needs |
|---|---|
| **OpenAI (example)** / **Anthropic Claude (example)** / **Google Gemini (example)** | Your API key from that provider |
| **Ollama on this computer (example)** | [Ollama](https://ollama.com) running on this machine with the model pulled (`ollama pull llama3.1:8b`). No key |
| **LM Studio on this computer (example)** | LM Studio's local server started, and **Model** set to the loaded model's id. No key |

Open the row, fill in **API Key** (and correct **Model** if needed), **💾 Update**,
then press **✅ Use for generation** so story ideas, post ideas and drafts use it.
Rows you don't want can be deleted, and they won't come back. Config Manager is the
recommended place for a key: encrypted at rest, scoped to one account, never in a
file git can see ([deploy-local.md §4.3](./deploy-local.md#43-the-llm-provider-key)
covers why the alternative is worse). Model ids go stale, so check your provider's
current list if a call fails with "model not found".

**Local models.** The container reaches your machine as `host.docker.internal`, and
the compose file maps that name on Linux too (`extra_hosts`). Small local models are
slower, and they follow the app's output instructions less reliably: HTML only, and
the JSON format for ideas. Expect the occasional idea list that fails to parse, and
regenerate. Each call is still bounded by `AFTERCARE_LLM_REQUEST_TIMEOUT` (180s), so a
very slow model shows the app's timeout message rather than hanging.

Requirements: Docker with the Compose plugin (Docker Desktop includes it) and ~2 GB of
disk. No Python, no `uv`, no `openssl` on the host — all three are inside the image.

## 4. What the first start creates

This is the part that differs from every other deployment. The image's entrypoint,
[`scripts/docker-entrypoint.sh`](../scripts/docker-entrypoint.sh), creates whatever
start-up artifact is missing before handing off to supervisord, so an empty `./data`
becomes a working install with no setup step.

It does that because `docker-compose.yml` sets **`AFTERCARE_BOOTSTRAP=true`**. Creating
artifacts is opt-in, and off in the image by default: a deployment that provisions these
from outside the container — Kubernetes, with Secrets and a PVC — must not have them
seeded underneath it, since a key generated inside a pod would be lost on the next
restart. On a single host there is nowhere else for them to come from, so this is the
deployment that asks for it.

What it creates:

| Artifact | Created by | Notes |
|---|---|---|
| The four session-token PEMs in `/keys` | [`generate-jwt-keys.sh`](../scripts/generate-jwt-keys.sh) | All four or none. Cheap to regenerate: it only ends existing sessions |
| `db_encryption.key` in `/keys` | [`generate-db-encryption-key.sh`](../scripts/generate-db-encryption-key.sh) | **Back this up.** See [§5](#5-back-up-datakeysdb_encryptionkey) |
| `BackEnd/db/persistent_data.sqlite` | [`create_user_database.py`](../scripts/create_user_database.py) | The accounts table. Per-user databases are still created at registration |

They are the same three generators [`setup-local.sh`](../scripts/setup-local.sh) runs on a
host, called with the container's paths — one implementation of each artifact, not a
second copy of the key generation.

The contract matches that installer's, too, and is what makes a restart safe:

- **Every step detects whether it is already done** and reports `already present`. A
  second start touches nothing.
- **Nothing is ever overwritten or regenerated.** It never passes `--force`.
- **A half-present set is an error, not something to repair.** Three of four PEMs, or a
  `persistent_data.sqlite` that is not a SQLite file, exits non-zero with a message
  naming the file. A mismatched key pair fails on every login, so guessing which half to
  replace would turn a clear failure into a silent one.
- **Both the key paths it writes come from the variables the app reads** —
  `AFTERCARE_JWT_KEYS_LOCATION` and `AFTERCARE_DB_ENCRYPTION_KEY_LOCATION` — so it cannot write
  somewhere the services do not look.

Set `AFTERCARE_BOOTSTRAP=false` in `.env` to turn it off here too — the container then
reports what is missing, starts anyway, and fails at the point of use, which is what you
want if you are supplying the keys yourself.

The entrypoint runs for *any* way of starting this image, but with the flag unset it only
looks and reports. So a `docker run` without it, and every Kubernetes deployment, creates
nothing at all — see
[deploy-k8s.md §4](./deploy-k8s.md#4-generate-keys-create-secrets-and-the-question-sets-configmap)
for why that is the right default there.

## 5. Back up `data/keys/db_encryption.key`

Before storing anything real. That file encrypts the `APIkey` column of every user's
`llms` table ([db_crypto.py](../BackEnd/src/db_crypto.py)). There is one key for all
users, no rotation path in the codebase, and no copy other than the file.

Lose it and every stored provider key is permanently unreadable. The failure is at least
loud — [`decrypt_value`](../BackEnd/src/db_crypto.py) raises rather than guessing, and
leaves the stored value alone, so putting the original key back recovers everything. But
nothing else will. [llm-keys.md](./llm-keys.md) has the full picture.

A file copy of `./data` with the stack stopped (`docker compose down`) is a complete
backup; restoring is the reverse. The four `.pem` files are the one part that is cheap to
lose.

## 6. Reaching it from another machine

The defaults assume you browse from the host running the container. `AFTERCARE_API_URL` and
`AFTERCARE_WWW_URL` are handed to your *browser*
([apiClient.py](../Web/src/aftercare-lib/apiClient.py)), so from anywhere else they must name
an address the browser can reach. Copy `.env.example` to `.env` and set both:

```ini
AFTERCARE_API_URL=http://192.168.1.10:8000
AFTERCARE_WWW_URL=http://192.168.1.10:8000
```

Set them if you change `AFTERCARE_BACKEND_PORT` too — that variable moves the *published*
port, and these two URLs are the only thing that has to follow it. (The ports inside the
container are fixed by the compose mappings; nothing else needs to stay in step.)

Behind a reverse proxy terminating TLS, both become the public `https://` URL. Give the
proxy a read timeout above `AFTERCARE_LLM_REQUEST_TIMEOUT` (default 180s) or it returns a 504
of its own before the app can report the timeout itself — the same constraint
[05-ingress.yaml](../k8s/05-ingress.yaml) carries in Kubernetes.

There is no TLS and no authentication in front of this stack. Fine on a machine you alone
use; put a proxy in front of it before anyone else can reach it, and read
[security-management.md](./security-management.md).

## 7. Why sqlite-web is not published

The image runs sqlite-web on port 8080 and the compose file leaves it unpublished, as a
commented-out line. It has no login and permits writes to `persistent_data.sqlite` — so
publishing it is an unauthenticated editor for every account on the network. The
Kubernetes ingress does not route it either.

To inspect data from the host only:

```yaml
- "127.0.0.1:8080:8080"
```

Never plain `"8080:8080"`, which binds every interface. Reading the files directly is
usually easier anyway:

```bash
uvx sqlite-web data/db/persistent_data.sqlite
```

## 8. Upgrading

The archive's pinned tag means upgrades are deliberate. You can do it in one of two ways.

**Download the newer package** and run its installer with the old folder:
`install.ps1 -From <old folder>` / `install.sh --from <old folder>`.
- It stops the old stack, moves `./data` and `.env` across, and installs.
- It refuses if the new folder already holds data. If the old stack won't stop, it
  moves nothing.
- Plugin state that lives in `./data` (a plugin's sign-in, for example) moves with it.

**Or edit the version** on the `image:` line of the archive's `docker-compose.yml` and
pull:

```bash
docker compose pull && docker compose up -d
```

`AFTERCARE_IMAGE_TAG` in `.env` has no effect on an archive: the release workflow replaces
the `${AFTERCARE_IMAGE_TAG:-latest}` reference with a literal tag when it pins the image (§2).
It only selects the image when running from a clone of `deploy/compose/`.

Data survives: it is on the host, and the entrypoint finds every artifact present and
changes nothing. Rolling back is re-pinning the older tag the same way — version tags are
immutable ([release.md](./release.md#rolling-back)).

## 9. Configuration reference

The compose file reads these from `.env`; `.env.example` documents each one. Full
variable reference, including the ones that only apply to a native run, is
[deploy-local.md §9](./deploy-local.md#9-configuration-reference).

| Variable | Default | Purpose |
|---|---|---|
| `AFTERCARE_IMAGE_TAG` | `latest` (pinned in a release archive) | Which published image to run |
| `AFTERCARE_WEB_PORT` | `8501` | Published port for the UI. Host-side only |
| `AFTERCARE_BACKEND_PORT` | `8000` | Published port for the API and Content Editor. Host-side only |
| `AFTERCARE_API_URL` | `http://localhost:8000` | What the browser calls for the API. See [§6](#6-reaching-it-from-another-machine). The web UI's own calls inside the container go to its port 8000 instead (`AFTERCARE_API_INTERNAL_URL`, fixed in the compose file, CORE-74) |
| `AFTERCARE_WWW_URL` | `http://localhost:8000` | Base URL for Content Editor links |
| `AFTERCARE_LLM_REQUEST_TIMEOUT` | `180` | Seconds the UI waits on an LLM-backed request |
| `AFTERCARE_PASSWORD_MIN_LENGTH` | `6` | Shortest password allowed at registration, in characters |
| `AFTERCARE_PASSWORD_MAX_LENGTH` | `64` | Longest, in characters. Passwords over 72 bytes are refused regardless ([password-hashing.md §3](./password-hashing.md#3-what-happens-when-you-register)) |
| `DEBUG` | `false` | Verbose LLM/request logging |
| `AFTERCARE_MCP_ENABLED` | `true` (set by the compose file; off in the image) | Lets an AI assistant work with your content at `AFTERCARE_API_URL/api/mcp`, using a token from **🔌 Connect an AI assistant** ([mcp.md](./mcp.md)). Set `false` to turn it off |
| `AFTERCARE_MCP_OAUTH_ENABLED` | `false` | OAuth sign-in for assistants that can't take a token ([mcp.md §6](./mcp.md#6-signing-in-with-oauth)). Only useful when the install is reachable over https from the internet |
| `AFTERCARE_WEB_URL` | `http://localhost:8501` | The web UI's address as your browser reaches it: where the OAuth consent screen opens |
| `AFTERCARE_CONFIG_PROFILE` | `personal` (set by the compose file) | Adds the example LLM rows from `BackEnd/config/personal/` to each new account. Set it to an empty value to seed only App Aftercare Default, as the cloud does |
| `AFTERCARE_BOOTSTRAP` | `true` (set by the compose file; off in the image) | Whether the container creates missing keys and the accounts database ([§4](#4-what-the-first-start-creates)) |

`.env` is read by Compose to fill in the `${...}` references, and deliberately **not**
passed into the container with `env_file`: the names used above for the *published* ports
are the same ones the app reads for the ports it *binds*, and injecting them would move
the processes out from under the mappings.

The seed config (channels, LLM definitions, prompt templates) and the survey question
sets are baked into the image and need no volume. To change them, see
[deploy-local.md](./deploy-local.md) and rebuild, or mount over
`/app/BackEnd/config` and `/app/Web/question-sets`.

The Bifrost LLM gateway ([llm-keys.md](./llm-keys.md)) is off here: with
`AFTERCARE_BIFROST_ENABLED` unset, every LLM call goes straight to the provider with the key
on the user's own row. It is a multi-user spend-control layer, and
[deploy-k8s.md](./deploy-k8s.md#optional-the-bifrost-llm-gateway) is where it belongs.

## 10. Troubleshooting

- **A permission error naming `/keys` or `/app/BackEnd/db`, or
  `cannot write ... to /keys`.** On Linux `./data` must be writable by UID 1000, the user
  the image runs as. Docker creates a *missing* bind-mount source itself, as root — which
  is why the archive ships both directories. Fix with
  `sudo chown -R 1000:1000 ./data`. Docker Desktop on Windows/macOS handles this itself.
- **`found an incomplete set of session-token keys`.** Some of the four PEMs in
  `data/keys` are missing or truncated. Restore the missing file, or delete all four and
  restart to regenerate the set — that only ends existing sessions. Never do the
  equivalent for `db_encryption.key` ([§5](#5-back-up-datakeysdb_encryptionkey)).
- **`exists but is not a usable SQLite database`.** `persistent_data.sqlite` is there but
  not a SQLite file. Nothing overwrites it, because that state is more likely a damaged
  database than a disposable one. Move it aside and restart — note that orphans the
  per-user databases beside it, which are named by the user ids it holds.
- **`port is already allocated`.** Set `AFTERCARE_WEB_PORT` / `AFTERCARE_BACKEND_PORT` in `.env`,
  and the two URLs to match if you moved the second ([§6](#6-reaching-it-from-another-machine)).
  `install.ps1 -Reconfigure` (`bash install.sh --reconfigure`) asks for them again and sets
  all four.
- **Two installs on one computer.** Each folder is its own install: Docker names its
  containers after the folder (`<folder>-aftercare-1`), so two can run at once if their
  ports differ. Run `docker compose` commands from the install's folder and use the service
  name, e.g. `docker compose logs aftercare`. Installs from before 0.2.1 used a fixed
  container name, `aftercare`, so a second one couldn't start beside them (CORE-73).
- **The container is `unhealthy` but the app works.** The healthcheck polls Streamlit's
  `/_stcore/health` and allows 60s of start-up, which covers generating an RSA key pair
  on a slow host. If it is persistent, `docker compose logs` has the reason.
- **Login fails, or the logs show `unable to open database file`.** `./data` is not the
  directory this install was set up in, or was restored incompletely.
- **The Content Editor opens blank, or saving a draft fails.** The browser cannot reach
  `AFTERCARE_WWW_URL` / `AFTERCARE_API_URL` ([§6](#6-reaching-it-from-another-machine)).
- **Content generation returns an error about the provider key.** No key is set on your
  account yet — Config Manager, per [§3](#3-start-it). The container never reads one from
  the environment.
