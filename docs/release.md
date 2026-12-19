# Cutting a release

A release produces two things:

1. **An immutable container image** in GitHub Container Registry that a cluster can pull.
2. **A Docker Compose package** attached to the release — `app-aftercare-<version>.zip`
   and `.tar.gz` — for people who want to run the app on one host rather than deploy it
   ([deploy-compose.md](deploy-compose.md)).

Both come from
[`../.github/workflows/publish-container.yml`](../.github/workflows/publish-container.yml):
the image is built from the repo-root `Dockerfile` (the same image described in
[deploy-k8s.md § 1](deploy-k8s.md#1-architecture-recap)), and the package is assembled
from [`../deploy/compose/`](../deploy/compose).

Package: **`ghcr.io/locol-media/app-aftercare`**

## Upgrading from Locol Content AI (0.2.0)

In 0.2.0 the product was renamed to **App Aftercare** (CORE-65). It's a clean break with
no compatibility layer, so an install from 0.1.x needs these steps:

- **Image:** `ghcr.io/locol-media/locol-content-ai` is now
  `ghcr.io/locol-media/app-aftercare`. The release package is `app-aftercare-<version>`.
- **Environment variables:** every `LOCOL_*` is now `AFTERCARE_*`, with the same names
  otherwise. An old name is ignored silently, which means its default applies, so
  rename them all in `.env`, the ConfigMap and any override.
- **Kubernetes:** the namespace, Deployment, Service, ConfigMap, PVC and Secrets are
  `aftercare…` instead of `locol-ai…`. Deploy into the new namespace, copy the volume's
  data and the key Secrets across, then delete `locol-ai`.
- **Compose:** the service and container are `aftercare`. Keep `./data`: the keys and
  databases carry over.
- **Assistant tokens:** they now start `aca_`. Old `lca_` tokens no longer work, so
  issue new ones under **🔌 Connect an AI assistant**.
- **Plugins:** the plugin contract is now 2.0.0 and its headers are `X-Aftercare-*`.
  Every plugin needs a release built for `^2.0`.
- **Existing accounts:** the marker LLM row is now called `App Aftercare Default`.
  Accounts created before the rename keep a row called `Locol AI Default`, which Bifrost
  provisioning no longer recognises. On the cloud edition, start those databases fresh.

## What publishes what

| Trigger | Tags produced | Release assets |
|---|---|---|
| Push to `main` | `:edge`, `:main-<short-sha>` | — |
| Release published, `v1.2.3` | `:1.2.3`, `:1.2`, `:1`, `:latest` | `app-aftercare-1.2.3.{zip,tar.gz}` |
| Release published, `v0.2.0` | `:0.2.0`, `:0.2`, `:latest` | `app-aftercare-0.2.0.{zip,tar.gz}` |
| Release published, `v1.0.0-rc.1` | `:1.0.0-rc.1`, and nothing else | `app-aftercare-1.0.0-rc.1.{zip,tar.gz}` |
| `workflow_dispatch` | whatever the ref it runs from would produce | — |

Three deliberate choices in that table:

- **No `:0` tag for 0.x releases.** A major-version tag that moves across breaking
  0.x releases is a trap, and this project is pre-1.0. The `{{major}}` rule is
  disabled for `v0.*` in the workflow.
- **Prereleases never get `:latest`.** Marking a release as a prerelease in the
  GitHub UI is enough; the workflow reads `release.prerelease`.
- **`:edge` and `:latest` are independent.** `:latest` only ever moves on a published
  non-prerelease release, so a merge to `main` cannot move what production pulls.

Only `:X.Y.Z` is immutable. Everything else moves.

Prereleases *do* get the compose package, unlike `:latest` — a release candidate is
exactly the thing someone should be able to download and try.

## The compose package

The `package` job stages [`deploy/compose/`](../deploy/compose) into
`app-aftercare-<version>/`, adds `LICENSE`, `COPYRIGHT` and `THIRD-PARTY-NOTICES.md`
(so the licence and notices travel with the package), and uploads a zip and a tarball
to the release.

Three things worth knowing about it:

- **It ships the installer** (`install.ps1`, `install.sh`; CORE-66, CORE-68). The job
  fails if either is missing or `bash -n` rejects `install.sh`, and marks `install.sh`
  executable in the tarball. The installer's YAML work runs in this release's own image
  (`/app/scripts/compose_install.py`), so the two are always the same version. Core's
  package never contains `plugins/`: the "with plugins" download is built by the plugin
  repository from this package.
- **The packaged compose file is pinned** to `:<version>`, rewritten from the
  `${AFTERCARE_IMAGE_TAG:-latest}` the repo copy carries. The job `grep`s to confirm the
  rewrite landed and fails if it did not — an archive that silently ran whatever
  `:latest` later became would defeat the point of downloading a version.
- **It is a separate job** holding `contents: write`, which the build job deliberately
  does not. It `needs: publish`, so the package never points at an image that has not
  been pushed yet.

The job requires the `v` prefix and fails the release without it, because the version in
the asset name has to match the image tag `type=semver` derived.

### The "with plugins" download (CORE-72)

After the package is attached, the job sends a `core-released` event
(`repository_dispatch`, payload `{"version", "repo", "prerelease"}`) to the repository
named by the variable **`PLUGIN_BUNDLE_REPO`**, using the secret
**`PLUGIN_BUNDLE_DISPATCH_TOKEN`**. That repository builds its own images and its
`app-aftercare-<version>-plugins-<version>` archive on this exact release, and creates
its release `v<version>`. The release notes here gain one line pointing at it.

- Either setting unset: the step says so and is skipped. The release still succeeds.
- The dispatch refused (expired token, renamed repository): the step fails **after** the
  package is uploaded, so the core release is complete; fix the setting and re-run the
  job, or run the plugins repository's workflow by hand.
- Core names no plugin: which repository is told is configuration. Today it is
  `locol-media/app-aftercare-plugins-open-source` upstream, and
  `locol-media-dev/app-aftercare-plugins-open-source` on the dev fork.

A release cut before `deploy/compose/` existed has no package, and nothing backfills one.
`workflow_dispatch` will not produce one either — the job is gated on the release event,
which a manual run does not carry. To add assets to an existing release, re-run that
release's own workflow run (`gh run rerun <id>`), which rebuilds the image from the tag
and uploads the package with `--clobber`.

## Cutting one

1. Decide the version. Both `BackEnd/pyproject.toml` and `Web/pyproject.toml` carry a
   `version` field; bump them together if you want them to match the tag — nothing
   enforces it, and the image tag is what actually identifies a build.
2. Create the release. Either in the GitHub UI (Releases → Draft a new release), or:

   ```bash
   gh release create v0.2.0 --generate-notes
   ```

   Add `--prerelease` for a release candidate.
3. Watch the build:

   ```bash
   gh run watch
   ```

4. Confirm the tags landed:

   ```bash
   docker buildx imagetools inspect ghcr.io/locol-media/app-aftercare:0.2.0
   ```

5. Deploy it by pinning the tag in `k8s/03-deployment.yaml` and following
   [deploy-k8s.md](deploy-k8s.md).

**The help page is part of a release.** `BackEnd/help/index.html` is generated from
[how-to-use.md](how-to-use.md). If the guide changed, run
`uv run --project BackEnd python scripts/generate_help_page.py` and commit the result.
`test_help_page.py` fails until you do.

**The plugin contract is part of a release.** Plugins in other repositories pin a
contract version and vendor [`plugin-contract/`](../plugin-contract/) from a release tag.
Before tagging, if the release changes the event catalogue, the decision format or the
plugin service API:

- bump `PLUGIN_CONTRACT_VERSION` in `BackEnd/src/plugins/contract.py`: minor for
  additions, major for changes or removals ([plugins.md §11](plugins.md#11-versioning-and-the-licence-boundary));
- run `uv run --project BackEnd python scripts/generate_plugin_contract.py`;
- add an entry to `plugin-contract/CHANGELOG.md` naming this release.

`test_plugin_contract_spec.py` fails if the generated files are stale, but not if the
CHANGELOG or the version bump is forgotten. Those are on you.

The release tag is what the workflow reads, so `v` is required (`v0.2.0`, not
`0.2.0`) — `type=semver` strips it when naming the image tags.

## Verifying provenance

Release builds (not `:edge`) get a signed SLSA provenance attestation pushed
alongside the image:

```bash
gh attestation verify \
  oci://ghcr.io/locol-media/app-aftercare:0.2.0 \
  --repo locol-media/app-aftercare
```

This proves the image was built by that workflow from this repo, which is worth
checking if an image shows up with a tag nobody remembers cutting.

## Rolling back

Version tags are immutable, so rollback is just re-pinning:

```bash
kubectl set image deployment/aftercare \
  aftercare=ghcr.io/locol-media/app-aftercare:0.1.0 \
  --namespace aftercare
```

Then make it durable by editing `image:` in `k8s/03-deployment.yaml` to match —
otherwise the next `kubectl apply` undoes it. Note the Deployment uses the
`Recreate` strategy with a single replica and a ReadWriteOnce volume, so a rollback
is a brief outage, not a rolling swap.

## First-time setup

Done once per repository, and not something the workflow can do for itself:

1. The workflow must exist on `main` in `locol-media/app-aftercare`. The image
   name comes from `${{ github.repository }}`, because `GITHUB_TOKEN` can only write
   to packages owned by the repo the workflow runs in — so running it from a fork
   publishes to the fork's own package, not upstream's.
2. The first push creates the package, **private by default**. Set visibility under
   repo → Packages → `app-aftercare` → Package settings. Public is the simpler
   choice and sits consistently with the GPLv3 source offer that goes with
   distributing the image (root `README.md`); private means every cluster needs a pull secret
   ([deploy-k8s.md](deploy-k8s.md#image-pull-secret-private-registries)).
3. Check Package settings → *Manage Actions access* lists this repository with
   **Write**. GitHub adds it automatically when the package is first pushed by the
   repo's own workflow, but verify rather than assume.
4. Check Settings → Actions → General → *Workflow permissions* is not restricted in
   a way that overrides the job's `packages: write`.
5. For the "with plugins" download: a fine-grained personal access token (or GitHub App
   token) with **Contents: read and write** on the plugins repository only, saved here
   as the secret `PLUGIN_BUNDLE_DISPATCH_TOKEN`, and the variable `PLUGIN_BUNDLE_REPO`
   set to that repository (`owner/name`). Give the token an expiry and a calendar
   reminder: when it lapses, releases still publish but the bundle step fails.

## Bumping the pinned `uv`

The `Dockerfile` pins the `uv` builder image (`ghcr.io/astral-sh/uv:0.12.23`) so a
release tag rebuilds identically months later. When bumping it, run the BackEnd suite
afterwards — `uv sync --frozen` is the build step most sensitive to the resolver
version, and both `uv.lock` files are lock-format revision 2:

```bash
docker build -t aftercare:check .
cd BackEnd && uv run pytest tests/ -v
```
