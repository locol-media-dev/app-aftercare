# Web

A [Streamlit](https://streamlit.io/) app that's the main entry point for App Aftercare's guided content-creation workflow: account login, business survey, campaign brainstorming, and handoff to the [Content Editor](../FrontEnd) for drafting. It talks to [BackEnd](../BackEnd)'s FastAPI service for everything — accounts, config, and LLM invocation.

See the [root README](../README.md) for how this fits into the overall project.

## User journey

`src/main.py` sets up navigation once a user is authenticated. The sidebar's **🔥 Hot List** opens `aftercare-lib/hotList.py`, the ideas you've starred and the ones you drafted most recently (the same lists as MCP "Catch me up"), and lists the starred ones under it as shortcuts. A user can make the Hot List their start page after login (CORE-46, CORE-47). The stages are:

1. **Home** — unauthenticated visitors see login/register forms (`POST /api/login-user`, `/api/register-user` on BackEnd); on successful login, `Web` mints its own session token locally — signing it with an RSA private key, then encrypting it to BackEnd's EC public key (see [Configuration](#configuration) and [docs/jwt.md](../docs/jwt.md)) — and shows a guided overview of the stages below.
2. **Find Your Voice** *(optional)* — write and save reusable "voice" profiles (writing-style prompts) that steer content generation; a project's chosen voice is layered onto the system prompt of every draft it generates. A voice can be written by hand, or recommended by the AI from a few pasted samples of your own writing.
3. **Business Survey** — describe the business/expertise; the survey feeds an LLM that returns initial content/story ideas.
4. **Campaign Projects** — turn a story idea into a project: complete a strategic survey to sharpen the angle, then brainstorm specific content ideas per channel. Each idea card has a ☆/⭐ toggle to mark the ones you're working on.
5. **Content Editor handoff** — once an idea has generated content, a link opens the [FrontEnd](../FrontEnd)-built Content Editor (served by BackEnd at `AFTERCARE_WWW_URL/www/index.html`) with the project/item/JWT passed via URL parameters.

A **Settings and Tools** section (Config Manager) lets a user manage which LLMs, channels, and prompt templates are available, and manage their saved voices. When `AFTERCARE_MCP_ENABLED` is on it also has **🔌 Connect an AI assistant**, where a user creates, scopes and revokes assistant tokens and downloads the Agent Skill ([docs/mcp.md](../docs/mcp.md)). With `AFTERCARE_MCP_OAUTH_ENABLED` on, an assistant signing in through OAuth lands on a consent screen in this app (`/?authorize=…`). The screen names the account being connected and approves through BackEnd with the user's session token.

## Module breakdown (`src/aftercare-lib/`)

- `helpLinks.py`, `helpTopics.py` — the ❓ Help links. `title_with_help(topic)` puts one at the top right of a heading; it opens the guide served at `AFTERCARE_WWW_URL/www/help/` at that topic's section, in a named window (`aftercare-help`) so the app tab is never navigated away from. A new screen adds a topic to `helpTopics.py` and a matching `<a id>` anchor to `docs/how-to-use.md`, then regenerates the page (`scripts/generate_help_page.py`); `BackEnd/tests/test_help_page.py` checks they line up.
- `pluginActions.py` — buttons that plugins declare (`ui_actions`, contract 1.2), drawn beside each ❓ Help link by `title_with_help` and in the sidebar. It fetches `GET /api/v2/plugin-ui/actions` once per login, opens an `st.dialog` built from the declared fields, and posts to `/api/v2/plugin-ui/actions/{plugin}/{id}` with the screen's Help topic as `screen`. All plugin copy goes through `plainText.escape_markdown`. With no plugins it draws nothing.
- `apiClient.py` — shared `AFTERCARE_API_URL`/`AFTERCARE_WWW_URL` constants, the `AFTERCARE_MCP_ENABLED`/`AFTERCARE_MCP_OAUTH_ENABLED` flags, and `get_api_headers()` (attaches the JWT bearer token) used by every other module.
- `session.py` — clearing a signed-in session from anywhere (Logout, or BackEnd refusing the token mid-session), including the per-user caches kept in session state.
- `assistantTokens.py` — the **🔌 Connect an AI assistant** page: create a token (shown once), list and revoke tokens and OAuth connections, the client config snippet, and the Agent Skill download.
- `channelsClient.py` — the enabled channels, fetched from BackEnd, for pickers and survey answers.
- `htmlSanitize.py`, `plainText.py` — model output is untrusted: HTML is reduced to a safe tag set before it's rendered, and short untrusted strings are escaped for Markdown.
- `configManager.py` — Settings UI: CRUD tabs for LLM configs (API keys masked after the first save), channels, and prompt templates.
- `survey.py` — the Business Survey, driven by `question-sets/business_survey_questions.yaml` and `business_survey_page_configs.yaml`.
- `surveyRequired.py` — shared required/optional handling for both surveys: the `*` marker, the per-page legend, and the check that names unanswered required questions.
- `projectSurvey.py` — Campaign Projects: project creation (`POST /api/projects`) and selection, the project survey (driven by the project's question set), brainstorming, the ☆/⭐ star toggle on each idea card, and the Content Editor handoff link.
- `projectState.py`, `surveyPages.py` — import-safe loaders (no `st.*` at import) for project data and question sets, and for the business survey's questions and pages, so the sidebar can use them without running a page's code.
- `findYourVoice.py` — saved-voice management: create a voice by hand or from pasted writing samples (`POST /api/findYourVoice`), and edit/clone/delete existing ones.
- `voices.py` — shared voice helpers: the session-cached voice list, and the `🎤 Voice` picker used by Campaign Projects, whose selection is stored per project via `GET/PUT /api/projects/{project_id}/voice`.
- `brainstorm_models.py`, `generate_items_models.py`, `models.py` — shared Pydantic request/response models for the brainstorm and content-generation endpoints.

## `question-sets/`

YAML files defining survey questions and page layouts: the business survey (`business_survey_questions.yaml`, `business_survey_page_configs.yaml`) and the project question sets (**Generated Story** `generated_story.yaml`, **Tell your story** `tell_your_story.yaml`, **Default Question Set** `strategic_questions.yaml`, each with its page config). Each project set has a one-line `description`, which the MCP `list_question_sets` tool shows. BackEnd reads the same directory for the MCP survey tools (`AFTERCARE_QUESTION_SETS_LOCATION`). Keeping these as data rather than code lets survey copy/flow change without a rebuild — in Kubernetes they can be deployed as their own ConfigMap (see [docs/deploy-k8s.md](../docs/deploy-k8s.md)).

In any of these question sets, a question is mandatory when it carries `required: true` and optional otherwise. The flag is read twice — to mark the question with a `*` (and caption the page accordingly) and to block **Next ➡️** until the required answers are filled in — via the shared helpers in `aftercare-lib/surveyRequired.py`, so the Business Survey and the Project Survey behave identically. Only `business_survey_questions.yaml` marks anything required today; the project question sets are entirely optional as shipped.

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `AFTERCARE_API_URL` | `http://localhost:$AFTERCARE_BACKEND_PORT` | Base URL for BackEnd API calls. The default follows `AFTERCARE_BACKEND_PORT` (`8000` unless set), so moving BackEnd off its default port needs no change here on a local run. Also the address shown to people (the MCP address), so it must be what a browser reaches. |
| `AFTERCARE_API_INTERNAL_URL` | *(`AFTERCARE_API_URL`)* | Where server-side calls go when that differs from the browser's address. Docker Compose sets `http://localhost:8000`, the container's own port, so a changed `AFTERCARE_BACKEND_PORT` doesn't break login (CORE-74). |
| `AFTERCARE_WWW_URL` | `http://localhost:$AFTERCARE_BACKEND_PORT` | Base URL used to build the Content Editor handoff link. Same default as above. |
| `AFTERCARE_WEB_PORT` | `8501` | Port this app listens on in the container image. Running Streamlit by hand takes `--server.port` instead; `run-web-debug.ps1` reads this as the default for its `-WebPort`. |
| `AFTERCARE_JWT_KEYS_LOCATION` | `../keys` | Directory containing `private_key.pem`, used to sign session tokens at login, and `enc_public_key.pem`, used to encrypt them to `BackEnd/`. |
| `AFTERCARE_LLM_REQUEST_TIMEOUT` | `180` | Seconds to wait on an LLM-backed request (brainstorming, content generation, voice analysis). Plain CRUD calls keep their own short timeouts. |
| `AFTERCARE_PASSWORD_MIN_LENGTH` / `AFTERCARE_PASSWORD_MAX_LENGTH` | `6` / `64` | The registration password rule, shown and checked on the form. BackEnd enforces the same values, so set them on both. |
| `AFTERCARE_MCP_ENABLED` | *(unset — off)* | Shows **🔌 Connect an AI assistant**. Must match BackEnd's setting. |
| `AFTERCARE_MCP_OAUTH_ENABLED` | *(unset — off)* | Shows the OAuth consent screen for assistants that sign in. Must match BackEnd's setting. |

## Running locally

One-time setup (from the repo root, if not already done):

```powershell
./scripts/setup-local.ps1                       # macOS/Linux: ./scripts/setup-local.sh
```

Among other things this generates the two JWT key pairs this app signs and encrypts logins with, and creates `BackEnd/db/persistent_data.sqlite`, the shared accounts database behind login and registration. Without them, the register/login calls this app makes to BackEnd fail. It skips anything already set up, so it is safe to re-run. See [docs/deploy-local.md §4](../docs/deploy-local.md#4-one-time-setup) for what each step does.

Then, from `Web/`:

```bash
uv run streamlit run src/main.py --server.port=8501
```

The app is then served at `http://localhost:8501` and expects `BackEnd` to already be running (see [BackEnd/README.md](../BackEnd/README.md)). The repo-root `run-web-debug.ps1` starts both together.
