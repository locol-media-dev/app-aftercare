# Install manifest (`aftercare-install.yaml`)

How a plugin joins a **Docker Compose** install of App Aftercare (CORE-67). Core's
installer (`install.ps1` / `install.sh` in the release package, CORE-66) finds
`plugins/<folder>/aftercare-install.yaml`, asks the owner whether to install each plugin,
and does the rest:
- it adds the plugin's override to `COMPOSE_FILE`;
- it merges every chosen plugin's `plugins.yaml` entry into the one file core reads;
- it names every plugin host in `AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS`;
- it builds or pulls, starts the stack, then runs the plugin's `after_start` script.

Apache-2.0, like the rest of `plugin-contract/`. Kubernetes installs don't use it.

| Path | What it is |
|---|---|
| `install-manifest.schema.json` | The format (JSON Schema 2020-12), `install_manifest: 1` |
| `fixtures/valid/<case>/` | Complete plugin folders the installer accepts |
| `fixtures/invalid/<case>/` | Plugin folders it refuses. `expect-error.txt` holds part of the message |

`install_manifest` is versioned on its own. It describes installation, not the wire, so
it doesn't move the runtime contract version.

## Example

```yaml
install_manifest: 1
name: example-provider                  # = the name of the plugins.yaml entry
summary: "Writes drafts with an example model service."
compose_override: compose/docker-compose.example-provider.yml
plugins_yaml_entry: compose/plugins-config/plugins.yaml   # exactly one entry
http_host: example-provider             # its Compose service name
build: local                            # local: built on the owner's computer; pull: pulled
questions:                              # optional, asked in order, answers go to .env
  - key: EXAMPLE_MODE
    prompt: "Which mode should it run in?"
    default: fast
    choices: [fast, careful]
  - key: EXAMPLE_FOLDER
    prompt: "A folder it may read (Enter: none)"
    platforms: [linux, mac]             # optional, default all three
    when: {key: EXAMPLE_MODE, equals: careful}   # optional
after_start:                            # optional, both or neither
  ps1: setup/after-start.ps1
  sh: setup/after-start.sh
```

## Rules the schema can't express

The installer checks these too, and refuses the whole install, before anything starts,
if any fails:
- every path exists, is inside the plugin's folder (no absolute path, no `..`), and is
  written with `/`;
- the `plugins_yaml_entry` file holds exactly one entry, named `name`, whose `url` host
  is `http_host`, and whose `contract` range accepts the installing core's contract
  version;
- a `when` names a question asked **earlier in the same manifest**;
- a `default` is one of the `choices`, when there are choices;
- no two plugins in one package share a `name` or an `http_host`, and none uses
  `aftercare` (core's service).

Question keys may not start with `AFTERCARE_` or `COMPOSE_` (core's and Compose's
names). There is no secret question type. `.env` is not a place for secrets (core's
rule 4), so a plugin that needs one creates it in its own init service.

## `after_start` scripts

The installer runs the `ps1` on Windows and the `sh` (with `bash`) elsewhere, after the
stack is up and core is healthy:
- **Working directory:** the compose folder, where `docker-compose.yml` and `.env` are.
  Run Compose commands from there.
- **Environment:**
  - `AFTERCARE_INSTALL_NONINTERACTIVE=1` when the owner chose `-Yes` / `--yes`. Don't
    prompt then: report what's left to do and exit non-zero;
  - `AFTERCARE_INSTALL_REASON` is `install` on the first run and `refresh` on a later
    run (re-run, rebuild or upgrade).
- **Exit code:** 0 means the plugin is ready. Anything else means it needs attention.
  Print why, in plain words, before exiting. The installer never stops on it and lists
  the plugin as "needs attention".
- **Idempotent:** a refresh runs it again. Find the work already done and say so in one
  line; don't redo it, and never undo what the owner set up.

The installer shows which script it's about to run. It runs with the owner's own rights
on their computer, so keep it short and readable.
