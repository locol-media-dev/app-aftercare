# QualityAssurance

Playwright page objects for the App Aftercare UI, in Python — the same language as
the app they drive.

## Setup

Four things have to be true before anything here runs: the app is up, the suite
is installed, the account it signs in as exists, and **that account has a working
LLM**. The last one is the easy one to miss, because nothing complains about it
until the first AI call.

### 1. The app is running

Web on :8501 and BackEnd on :8000 — see
[docs/deploy-local.md](../docs/deploy-local.md). The suite does not start them.
A quick check that both answer:

```powershell
Invoke-WebRequest http://localhost:8501 -UseBasicParsing | Select-Object StatusCode
Invoke-WebRequest http://localhost:8000/docs -UseBasicParsing | Select-Object StatusCode
```

### 2. The suite is installed

```bash
cd QualityAssurance
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # Linux/macOS: .venv/bin/python
.venv/Scripts/python -m playwright install chromium
```

Unlike `BackEnd/` and `Web/`, this directory has no `pyproject.toml` — it is a plain
`venv` + `requirements.txt` project, so `uv sync` does not apply here and reports
"No `pyproject.toml` found". Note also that every command in this README invokes
`.venv/Scripts/python -m <tool>` rather than `.venv/Scripts/pytest`. That is worth
keeping: the `.exe` launchers pip installs carry the absolute path of the `python.exe`
that created them, so they break with `Failed to canonicalize script path` if the
checkout is ever moved or renamed, while `python -m` does not. To repair them after a
move, rewrite just the launchers with
`.venv/Scripts/python -m pip install --force-reinstall --no-deps pytest playwright`.

### 3. An account to sign in as

Everything signs in as `QA_USERNAME` / `QA_PASSWORD`, which default to
`user01` / `user01`. `scripts/register_user.py` creates that same account if it
does not exist yet, and does nothing if it does:

```bash
.venv/Scripts/python scripts/register_user.py
```

To work on a different account, set the variables once and every script,
including `register_user.py`, follows them:

```powershell
# PowerShell
$env:QA_USERNAME = 'test02'; $env:QA_PASSWORD = 'blahTest02'
```

```bash
# bash
export QA_USERNAME=test02 QA_PASSWORD=blahTest02
```

`user01` is exactly the app's default password minimum of 6 characters
(`AFTERCARE_PASSWORD_MIN_LENGTH`, `BackEnd/src/password_policy.py`). Against a
deployment that raises it — the cloud edition's password-policy plugin requires
12 — pick a longer password and set `QA_PASSWORD` to match, as above.

### 4. That account has a working LLM key

**This is per account, not per install.** Each user has their own SQLite file
(`BackEnd/db/users/<user_id>.sqlite`), and the LLM configuration lives in its
`llms` table. Configuring a model for `user01` does nothing for `test02`.

A new account is seeded with a single row, **App Aftercare Default**, copied from
[`BackEnd/config/default/llms/llm.yaml`](../BackEnd/config/default/llms/llm.yaml).
That seed carries a name and an API style and nothing else — no URL, no model, no
key. In the cloud deployment Bifrost fills the row in with a budget-capped virtual
key on the user's first request ([docs/llm-keys.md](../docs/llm-keys.md)). Locally
Bifrost is off, so **the row stays empty until someone fills it in by hand**:

1. Sign in to the app as the account the suite will use.
2. **Settings and Tools → ⚙️ Config Manager → 🤖 LLMs**.
3. On **App Aftercare Default**, fill in **API URL**, **Model** and **API Key** for
   your provider (any OpenAI-compatible endpoint works with the seeded `openai`
   API style), and save. The key is encrypted at rest and shown masked after that.

What happens without it depends on what you run:

| What you run | Without an LLM key |
|---|---|
| `pytest -m smoke` | **Passes.** It is read-only and calls no LLM, so it cannot tell you whether the key works. |
| `scripts/register_user.py` | Passes. Registration never touches the LLM. |
| `scripts/01_…` | Fills in and **saves the business survey**, then fails at ✨ Generate Story Ideas with `❌ Failed to generate story ideas` and exits 1. The survey is still saved — the account is half-seeded. |
| `scripts/02_…` | Fails: it needs the story ideas `01` did not produce. With `--no-generate` it would still need them. |
| `scripts/03_…` | Needs a project with ideas. `--no-generate` skips its one brainstorm call. |
| `scripts/05_…` | Fails at the draft it generates for itself, unless `--idea` names an idea that already has one. |

The failure message the app shows is generic and does not say "no LLM
configured", so if `01` dies at that step on a fresh account, check the 🤖 LLMs
tab before anything else.

### Configuration

`config.py` reads everything from environment variables, so the same page
objects can point at a local run, a container or a cluster without touching
code:

| Variable | Default | Notes |
|---|---|---|
| `QA_WEB_URL` | `http://localhost:8501` | The Streamlit app |
| `QA_API_URL` | `http://localhost:8000` | BackEnd, which also serves the Content Editor under `/www` |
| `QA_USERNAME` / `QA_PASSWORD` | `user01` / `user01` | The account every test and script signs in as, and the one `register_user.py` creates. `--username` / `--password` override it for that script alone |
| `QA_LOGINS_PER_MINUTE` | `8` | How many logins a run sends per minute. BackEnd allows 10 a minute per IP, so a full run paces itself below that, and a login it still refuses for that reason is tried once more after a minute. A refused login fails at once with the app's message, and the password field is blanked first so failure output never shows it |
| `QA_TIMEOUT_MS` | `15000` | Ordinary waits. **Set `60000` for the scripts**: on a project with a dozen or more ideas the insights screen can take longer than 15s to settle |
| `QA_LLM_TIMEOUT_MS` | `240000` | Waits on AI calls. Keep it above BackEnd's `AFTERCARE_LLM_REQUEST_TIMEOUT` (180s) so a backend timeout surfaces as the app's own error rather than as a Playwright one |

A full scripted run against `user01`, from PowerShell, looks like this:

```powershell
$env:QA_TIMEOUT_MS = '60000'
.venv\Scripts\python scripts/01_business_survey_and_story_ideas.py
.venv\Scripts\python scripts/02_project_from_story_idea.py
.venv\Scripts\python scripts/03_idea_box.py
.venv\Scripts\python scripts/05_content_editor.py
```

Remember that the scripts **write to that account** (see [Scripts](#scripts)) —
pick one whose data you do not mind losing.

## What is covered

Two applications are covered:

| Page object | Screen | Route |
|---|---|---|
| `LoginPage` | Landing page: hero, 🔐 Login, 📝 Register | `/` |
| `HomePage` | "Welcome back" and the four stage cards | `/` |
| `Sidebar` | The global nav: Home, survey pages, projects, ideas, settings | *(every page)* |
| `BusinessSurveyPage` | Stage 2 survey and the Stage 2b story brainstorm | `/survey` |
| `CampaignProjectsPage` | Stage 3: create project, project survey, insights, post ideas, content generation | `/projectSurvey` |
| `IdeaCard` / `IdeaEditPanel` | One post idea and its ✏️ Edit panel | *(component)* |
| `FindYourVoicePage` | Stage 1 writing-style profiles | `/findYourVoice` |
| `ConfigManagerPage` | ⚙️ LLMs, Channels, Prompt Templates | `/configManager` |
| `ContentEditorPage` | Stage 4 Quill editor, served by BackEnd | `/www/index.html` |
| `ConnectAssistantPage` | 🔌 Connect an AI assistant: create, list and revoke assistant tokens, download the skill (only with MCP on) | `/assistantTokens` |
| `HotListPage` | 🔥 Hot List: ⭐ Starred and 🕒 Recently worked on tables, star toggles, Open, and the start-page toggle | `/hotList` |
| `AssistantConsentPage` | The OAuth consent screen an assistant's sign-in lands on (only with MCP OAuth on) | `/?authorize=…` |
| `MyAppsPage` | 🧩 My Apps: adding an app, its page (summary card, checks board, More checks), the 📄 run view and ⚙️ settings dialogs, 🗓 schedule, ✏️ edit and delete (only with an app-scanner plugin) | `/myApps` |

`IdeaCard` also has `is_starred()` / `toggle_star()`, `Sidebar` has `go_to_hot_list()`,
`working_on_items()` / `open_working_on()` for the starred ideas under **🔥 Hot List**, and `CampaignProjectsPage.open_idea_from_sidebar()`
reaches an idea in a project made elsewhere (for example over MCP).

**Beyond the browser**, [`mcp_client.py`](./mcp_client.py) is a small standard-library
client for the app's MCP interface (`/api/mcp`). It is used to set up data quickly without
AI calls, and to check that what an assistant does shows up in the web app.

Every `StreamlitPage` has `help_link()` / `help_links()`, `Sidebar` has `help_link()` and
`ContentEditorPage` has `help_link`: the ❓ Help links, which open the guide
(`/www/help/index.html#<section>`) in a separate window. `tests/test_help.py` checks each
lands on its section and leaves the app tab as it was.

## Running

After [Setup](#setup):

```bash
.venv/Scripts/python -m pytest -m smoke
.venv/Scripts/python -m pytest -m smoke --headed          # watch it
```

`tests/test_smoke.py` is a small read-only suite whose job is to fail when a UI
change breaks a locator. It writes nothing and calls no LLM. Tests that do
either should carry the `writes` or `llm` marker.

## MCP tests

These need a deployment with **`AFTERCARE_MCP_ENABLED`** on. Docker Compose has it on by
default. Elsewhere, set it on both services. Without it they skip. They need no LLM,
except the ones marked `llm`.

```bash
.venv/Scripts/python -m pytest -m "mcp and not llm"
.venv/Scripts/python -m pytest -m mcp                 # plus one real draft + revision
.venv/Scripts/python -m pytest -m oauth               # needs MCP OAuth too, see below
```

**Tokens.** The run creates its own two assistant tokens through the real **🔌 Connect
an AI assistant** page, once: "QA suite all …" and "QA suite read …". It revokes them at
the end (`conftest.assistant_tokens`).

**Repeated runs.** The app lets one user create 10 tokens an hour. If a run fails with
"You've created a lot of tokens in the last hour", create two tokens on the Connect page,
one with all three kinds of access and one with Read only. Set them as `QA_MCP_TOKEN` and
`QA_MCP_READ_TOKEN`; the suite then uses them and creates none. Run with
`QA_TIMEOUT_MS=60000` once the account has accumulated many `QA MCP …` projects,
because the sidebar lists them all.

**Test data.** Most tests make a fresh campaign over MCP, called `QA MCP <date time>`,
with two post ideas and no AI call (`conftest.campaign`). Projects can't be deleted, so
each such test leaves one project behind; its ideas are deleted afterwards. Use an
account whose data you don't mind.

| File | What it checks |
|---|---|
| `test_mcp_interface.py` | The endpoint over HTTP: 401 without a valid token, the instructions (including the one-account rule), the full catalogue, read-only scope, a whole campaign without AI (survey answers, ideas, stars, drafts, voices, prompts, resources), the replace and cap guards. `llm`: generate then revise a draft |
| `test_connect_assistant.py` | The Connect page: a token is shown once and works, scopes match, revoking cuts the assistant off, the skill downloads as a zip |
| `test_stars.py` | ☆/⭐ on the idea card, ⭐ in the sidebar, **⭐ Working on**, and each agreeing with `get_overview` both ways. A star survives editing the idea and goes when the idea is deleted |
| `test_hot_list.py` | 🔥 Hot List matches `get_overview`; star from Recent and unstar from Starred (sidebar and MCP agree); a star set over MCP shows on 🔄 Refresh; Open lands on the idea; the Hot List as the start page applies once per login |
| `test_mcp_in_web.py` | What an assistant does over MCP shows in the web app (project, ideas, a saved draft on the card, voice, survey answer), and a project made in the web app is visible over MCP. Projects made in both places at once are both kept |
| `test_mcp_oauth.py` | OAuth sign-in end to end: register, authorize with PKCE, log in, Allow/Deny, exchange the code from the Return link, use the token. Covers the consent screen naming the signed-in account, refresh rotation, revoking on the Connect page, a replayed code and a reused request |

**OAuth** additionally needs `AFTERCARE_MCP_OAUTH_ENABLED=true`, and `AFTERCARE_WEB_URL` set to the
web app's address as the browser running the tests reaches it (`QA_WEB_URL`). Without
them the `oauth` tests skip.

## My Apps tests

`tests/test_my_apps.py` (markers `scanners`, `writes`) runs a real check end to end
(CORE-62 … CORE-64):
1. Add an app, then check its summary card, Overall line and recommended checks.
2. Turn on the recommended checks and wait for the code scanner to finish.
3. Read its plain result line.
4. Open 📄: What happened, the grouped findings, and Technical details with the
   scanner's own output (masked).
5. Change the schedule from 🗓, edit the app info, and turn the check off from ⚙️.
6. Delete the app.

The tests run in file order on that one app, because a scan takes a while. A test
whose step before it failed skips.

They need an install with an app-scanner plugin: in practice the Compose install
with the open-source plugins. Without one they skip. The code scanner must be allowed
to read the fixture folder, [`fixtures/scan-app`](./fixtures/scan-app), which pins an
old `lodash` so there's always something to find. Put this checkout inside
`APP_SCANNER_ROOT_1`, or set these:

| Variable | Default | |
|---|---|---|
| `QA_SCAN_APP_FOLDER` | this checkout's `fixtures/scan-app` | the folder as the *host* sees it |
| `QA_CODE_SCANNER` | `Trivy` | the code scanner's display name |
| `QA_SCAN_TIMEOUT_S` | `900` | how long a scan may take (the first Trivy run downloads its database) |

```bash
QA_TIMEOUT_MS=60000 .venv/Scripts/python -m pytest -m scanners
```

**What happened** shows the AI reading when the QA account has a model, and core's own
plain summary when it doesn't; the test accepts either. `test_reopening_shows_the_saved_reading`
skips without a model.

**Mind a single-owner model provider.** The Claude Code plugin serves one account, and
pins the first one that asks unless `CLAUDE_PLUGIN_OWNER_USERNAME` names the owner. Set
that on the install before running this suite as another account, or the QA account
takes Claude Code away from the owner.

**Running everything at once** can trip login's 10-a-minute limit, because the suite
signs in for every test. Tests then error at setup ("Welcome back" not found). Run the
markers separately, or rerun the errored tests.

## BackEnd unit tests

This folder only tests what a browser can see. The API, auth, registration and
plugin rules are covered by BackEnd's own pytest suite, which is the place to start
because it is fast and needs none of the setup above:

```bash
cd ../BackEnd
uv run pytest tests/ -v        # about 700 tests, a few minutes
uv run pytest tests/test_password_policy.py -v    # one file
```

| | BackEnd unit tests | This suite |
|---|---|---|
| Needs the app running | No — hermetic | Yes, Web and BackEnd |
| Needs an account or an LLM key | No — fixtures make throwaway keys and temp databases | Yes (see [Setup](#setup)) |
| Installed with | `uv` (BackEnd has a `pyproject.toml`) | the `.venv` here |
| Run from | `BackEnd/` — `main.py` mounts `www/` by relative path at import time | `QualityAssurance/` |
| Covers | Every `/api/` route requires a token, session tokens, registration and the password rule, holds, the plugin architecture and its published contract, stars, and the MCP interface including OAuth and the one-user binding | Locators, the Streamlit flows, the Content Editor, and MCP as an assistant sees it |

[BackEnd/README.md#tests](../BackEnd/README.md#tests) lists what each test file
covers.

`test_plugin_contract_spec.py::test_echo_plugin_imports_nothing_from_core`
checks the licence boundary by parsing the echo plugin's own `.py` files under
`examples/plugins/echo/`. It skips hidden folders, `venv/` and `__pycache__/`,
because a `.venv` made there to run the plugin holds third-party packages, and one
of them importing a module called `main` used to fail the test as a core import.
A virtualenv under any other name would still be scanned.

## A full run, in order

Cheapest and most fundamental first, so a failure stops you before the slow parts:

1. **BackEnd unit tests** — `uv run pytest tests/` from `BackEnd/`. No services,
   under a minute.
2. **Smoke** — `.venv/Scripts/python -m pytest -m smoke` from here. Read-only,
   no LLM, about a minute.
3. **MCP, no AI** — `.venv/Scripts/python -m pytest -m "mcp and not llm"` (needs
   `AFTERCARE_MCP_ENABLED`). A few minutes; writes a `QA MCP …` project per test.
4. **Scripts** — `register_user.py`, then `01`, `02`, `03`, `05` with
   `QA_TIMEOUT_MS=60000` (see [Configuration](#configuration)). These write to the
   account and make real LLM calls; budget several minutes.

## Scripts

`scripts/` holds runnable walkthroughs built on the same page objects — useful
for seeding an account or watching a whole flow end to end. **The number prefix
is the running order**: each one leaves behind the state the next expects, and
they follow the app's own stages. `scripts/README.md` has the full sequence and
which numbers are still unwritten.

```bash
# create the account the rest of them run against (QA_USERNAME / QA_PASSWORD,
# default user01 / user01) - then give it an LLM key (see Setup)
.venv/Scripts/python scripts/register_user.py

# stage 2 and 2b: fill in the business survey as one persona, then generate story ideas
.venv/Scripts/python scripts/01_business_survey_and_story_ideas.py
.venv/Scripts/python scripts/01_business_survey_and_story_ideas.py --headed --slow-mo 300
.venv/Scripts/python scripts/01_business_survey_and_story_ideas.py --no-generate

# stage 4: draft an idea, edit it in the Content Editor, prove the save persists
.venv/Scripts/python scripts/05_content_editor.py
```

Unlike the smoke suite these **write to the account they sign in as**: there is
one business survey per account so it replaces what was there, and generating
story ideas discards the previous set and costs a real LLM call.

## Writing a test

```python
def test_first_idea_can_be_selected(logged_in):
    projects = CampaignProjectsPage(logged_in.page)
    projects.use_project("Restoring vintage bicycles")

    idea = projects.idea(projects.idea_titles()[0])
    idea.select_for_generation()

    assert projects.selected_count() == 1
```

## What the page objects know about Streamlit

These are the details that decide every locator, all verified against the
running app (Streamlit 1.49.1). They are the reason a generic Playwright
approach struggles here.

**A page load signs you out.** Authentication lives in `st.session_state`, which
a reload discards, so `page.goto("/survey")` lands on the landing page rather
than the survey. `Sidebar` is the only supported way to move between pages;
`open()` is for the landing page.

**`key=` is the hook.** A widget created with `key=x` gets a `st-key-x` class on
its container, and it is the only stable, human-chosen handle Streamlit gives
you. Both surveys pass each question's YAML field key straight through, so a
question is addressed as `st-key-business_name` rather than by its prose — and
`BusinessSurveyPage.PAGE_FIELDS` records those keys so a rename in
`Web/question-sets/` fails loudly rather than silently mismatching.

Per-record widgets follow the same rule with the record's id appended:

| Widget | Key |
|---|---|
| Project survey question | `<question_key>_<project_id>` |
| Idea: edit / checkbox | `edit_<idea_id>` / `select_<idea_id>` |
| Idea edit panel fields | `edit_title_<idea_id>`, `edit_desc_<idea_id>`, … |
| Config Manager row | `llm_name_<id>`, `channel_name_<id>`, `prompt_name_<id>` |
| Sidebar project / idea | `nav_project_<id>` / `nav_idea_<id>` |

`Sidebar.project_id(name)` and `IdeaCard.idea_id` recover those ids from the
DOM, so tests keep talking in names.

**A button with `help=` renders twice** — once inside a `stTooltipHoverTarget`,
once hidden alongside it. Every button locator filters on `:visible`, or strict
mode fails on the duplicate.

**Button labels sit in a nested `<p>`,** and role-name matching is a substring
match, so "Next ➡️" would also match a longer label containing it. Buttons are
matched with `p:text-is(...)`, which is exact.

**Widget labels become the field's `aria-label`** — including the escaped ` \*`
that marks a required question. That escape is the second reason to prefer keys
over labels; `input_by_label()` is there for the widgets that have no key.

**Waiting is explicit, and it has a trap.** Streamlit re-runs the whole script
on every interaction, and an interaction reaches the server over a websocket, so
the app takes a moment to flip out of idle. Checking whether it is busy *the
instant* you click sees the previous run's idle state and returns before
anything has re-rendered — the smoke suite caught exactly that. `wait_until_idle()`
therefore settles briefly (`SETTLE_MS`), then waits for Streamlit's own
`data-test-script-state` to read `notRunning` *and* for every container to drop
its `data-stale` flag. Each interaction helper calls it already.
`wait_for_llm()` is the same wait on the much longer AI timeout — keep
`QA_LLM_TIMEOUT_MS` above BackEnd's own `AFTERCARE_LLM_REQUEST_TIMEOUT` so a backend
timeout surfaces as the app's error message rather than as a Playwright one.

**`st.container(border=True)` has no testid of its own** in 1.49 — a saved voice
row is just a `stVerticalBlock`, so it is found as the innermost block holding
that voice's name.

## Notes on the app's own behaviour

Worth knowing before writing assertions, all documented in
[docs/how-to-use.md](../docs/how-to-use.md):

- **One business survey per account.** Saving replaces the previous answers.
- **Regenerating story ideas replaces the whole previous set.** 🗑️ Clear Story
  Ideas only hides them; the project page's 🗑️ Clear Strategic Response really
  deletes.
- **A project's question set is fixed at creation** and decides which questions
  its survey asks.
- **The first generated post idea is always the series introduction.**
- **📝 Content Editor appears on an idea only once it has a draft**, which is
  what "Unlocks later" on the Stage 4 home card means.
- **Content generation is capped at 25 ideas per batch**, and an open idea edit
  blocks sidebar navigation until it is saved or cancelled.
