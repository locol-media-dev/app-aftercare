# Content Editor — interface and process flow

The **Content Editor** is the rich-text authoring surface where generated content
gets reviewed, re-prompted, and saved. Its source lives in
[`FrontEnd/`](../FrontEnd) (plain JavaScript on top of a vendored
[stencil-quill](https://github.com/KillerCodeMonkey/stencil-quill) build); the
compiled output is committed to [`BackEnd/www/`](../BackEnd/www) and served by
the FastAPI service as static files at `/www/index.html`.

It is **not** a standalone service. It has no server of its own, no session store
and no environment configuration — it is a static page that calls `BackEnd`'s
REST API relative to whatever origin served it, authenticated by a JWT handed to
it by [`Web`](../Web).

This document records that interface: what `Web` hands over, which endpoints fire
in what order, the shape of each payload, and how an edit made in the editor
finds its way back into the Streamlit idea list. A [findings](#findings) section
at the end lists the defects turned up while tracing the flow that are still
open — the ones that have since been fixed have been removed from it.

---

## Table of contents

- [1. Entry — the handoff from Web](#1-entry--the-handoff-from-web)
- [2. Bootstrap — three parallel fetches](#2-bootstrap--three-parallel-fetches)
- [3. The selection cascade](#3-the-selection-cascade)
- [4. Prompt assembly](#4-prompt-assembly)
- [5. The two write paths](#5-the-two-write-paths)
- [6. Round trip back to Web](#6-round-trip-back-to-web)
- [7. What gets persisted per interaction](#7-what-gets-persisted-per-interaction)
- [8. Build and deploy relationship](#8-build-and-deploy-relationship)
- [Findings](#findings)

---

## 1. Entry — the handoff from Web

The editor is reached from a **📝 Content Editor** link button on a campaign
idea card in the Streamlit app. The button is rendered only when the idea has
non-empty `generated_content`
([`Web/src/aftercare-lib/projectSurvey.py:1211-1213`](../Web/src/aftercare-lib/projectSurvey.py#L1211-L1213)) —
which is why the Stage 4 card on the Web landing page is labelled
*"🔒 Opens from inside a Campaign Project once you've generated content for an
idea."*

The URL is built at
[`projectSurvey.py:1291`](../Web/src/aftercare-lib/projectSurvey.py#L1291):

```python
content_editor_url = f"{AFTERCARE_WWW_URL}/www/index.html?project_id={project_id}&item_id={idea_id}#jwt={jwt_token}"
```

Three things ride on that URL, and they are the entire contract:

| Parameter | Meaning |
|---|---|
| `project_id` | The campaign project. Matches a row in the user's `projects` table. |
| `item_id` | The **post idea id** (`post_ideas.id`). |
| `jwt` | Session token minted by `Web` at login — an RS256-signed JWT sealed in an ECDH-ES+A256KW JWE, so its contents are opaque to this page ([jwt.md](./jwt.md)). In the **fragment**, not the query string — browsers never transmit a fragment, so it stays out of access logs and `Referer` headers. The editor strips it from the URL as soon as it reads it. |

`AFTERCARE_WWW_URL` comes from
[`Web/src/aftercare-lib/apiClient.py:5`](../Web/src/aftercare-lib/apiClient.py#L5)
(default `http://localhost:8000`). The editor itself needs no environment
variables at all.

**Why `item_id` is the idea id.** When the user drafts selected ideas, the draft
batch ([`domains/drafting/service.py`](../BackEnd/src/domains/drafting/service.py))
adds each drafted idea to the editor's item list as a `DropDownItem` whose `id` is the
idea's own id and whose `parent` is the project. That shared identifier is what lets
the editor's item dropdown, the draft versions and the Web idea card all refer to the
same thing. (Step 4 replaces the item list with the post ideas themselves.)

On load, `captureSessionToken()` in
[`auth.js`](../FrontEnd/src/includes/auth.js) — the first script the page
loads — copies the JWT into a `jwt_token` cookie
(`path=/; max-age=86400; SameSite=Strict`, plus `Secure` over https) and then
`history.replaceState()`s the token out of the URL.
`getUrlParameters()` in [`dynamic-dropdowns.js`](../FrontEnd/src/includes/dynamic-dropdowns.js#L10-L20)
keeps `project_id`/`item_id` for auto-selection. From then on every request
attaches the token as a bearer header:

```js
headers['Authorization'] = `Bearer ${jwt}`;
```

On the server, each API route depends on `ensure_user_context`
([`BackEnd/src/main.py:158-173`](../BackEnd/src/main.py#L158-L173)), which verifies
the token — decrypting it with `enc_private_key.pem`, then checking the signature
inside against `public_key.pem` — sets the current user in a `ContextVar`, and
repairs any missing default channels/LLMs/prompts. All subsequent SQLite access
is routed to that user's own database file.

## 2. Bootstrap — three parallel fetches

Three independent `fetch` calls fire at script-parse time, each constructing a
`Dropdown` inside its own `.then()`:

| Endpoint | Dropdown | Editable? |
|---|---|---|
| `GET /api/v2/projects` | Project | read-only (projects are managed on Campaign Projects) |
| `GET /api/get-channels/` | Channel | read-only (`readOnly=true`) |
| `GET /api/get-llms/` | LLM | read-only |

The item dropdown is created empty alongside the project dropdown and populated
later by the cascade. It is read-only too: its entries are the project's post ideas,
the same list the Campaign Projects page shows (v2 refactor step 4, fixing L-01). The
editor used to keep its own `items` list and send the whole project or item list back
on every add, rename or delete.

`GET /api/get-llms/` uses a dedicated reader,
[`retrieve_llm_dropdown_values()`](../BackEnd/src/persist_data.py#L148-L172),
that projects only `id, name, model` — the `APIkey` column (Fernet-encrypted at
rest) is deliberately never sent to the browser.

There is no ordering guarantee between these three fetches. See
[finding 2](#2-bootstrap-race-on-deep-link).

## 3. The selection cascade

Every dropdown selection funnels through the same method,
[`Dropdown.updateSelectedEntry()`](../FrontEnd/src/includes/dynamic-dropdown-class.js#L122-L134),
which does three things: records the selection, invokes that dropdown's own
`refreshSelection` callback, and then calls the shared, cross-file
`refreshScreenContent()`.

```mermaid
sequenceDiagram
    autonumber
    participant W as Web (Streamlit)
    participant B as Browser (Content Editor)
    participant A as BackEnd (FastAPI)
    participant D as SQLite (per-user)

    W->>B: open /www/index.html?project_id&item_id (jwt in URL fragment)
    Note over B: JWT (fragment) → jwt_token cookie,<br/>then stripped from the URL,<br/>params stashed for auto-select

    par bootstrap (no ordering guarantee)
        B->>A: GET /api/v2/projects
        A->>D: SELECT … FROM projects
        A-->>B: {items: [{id,name,…}]}
    and
        B->>A: GET /api/get-channels/
        A-->>B: [{id,name,…}]
    and
        B->>A: GET /api/get-llms/
        A->>D: SELECT id,name,model FROM llms
        A-->>B: [{id,name,model}]
    end

    B->>B: auto-select project from URL
    B->>A: GET /api/v2/projects/{project_id}/ideas
    A-->>B: {items: IdeaDTO[], version}
    B->>B: auto-select item (deferred 300 ms)

    B->>A: GET /api/v2/projects/{p}/ideas/{item_id}/draft
    A->>D: newest row in draft_versions for the idea
    A-->>B: DraftVersion (or 404 no_draft)
    Note over B: selects that version's<br/>channel and LLM

    B->>A: GET /api/v2/channels/{channel_id}/templates
    A->>D: JOIN prompts / prompt_tags / channel_tags
    A-->>B: [{id,name,template,tag_array}]

    B->>A: GET /api/open-llm/{llm_id}
    Note over A: validates the config only —<br/>agents are built per request

    B->>A: GET /api/v2/projects/{p}/ideas/{item_id}/drafts?limit=50
    A->>D: draft_versions, newest first
    A-->>B: {items: DraftVersion[], next_cursor}
    Note over B: editor ← newest version;<br/>fields, template, panes and LLM<br/>from this browser's localStorage
```

| Selection | `refreshSelection` callback | Endpoint | Effect |
|---|---|---|---|
| **Project** | `refreshItemDropdown` | `GET /api/v2/projects/{project_id}/ideas` | Lists the project's post ideas (by title); clears item, channel and LLM selections. |
| **Item** | `checkItemLLMChannelCombos` | `GET /api/v2/projects/{p}/ideas/{item_id}/draft` | Selects the channel and LLM of the idea's current draft (its newest version); clears both when it has none. |
| **Channel** | `refreshPromptList` | `GET /api/v2/channels/{channel_id}/templates` | Loads matching prompt templates (a JSON array of `{id, name, template, tags}`) and builds the tag-filter dropdowns. |
| **LLM** | `openSelectedLLM` | `GET /api/open-llm/{llm}` | Validates that the model and its key are usable, so a bad config surfaces at selection time rather than on the first Submit. Retains no state — a re-prompt builds its own agent from the `llm_id` it sends. |
| *(any)* | `refreshScreenContent` | `GET /api/v2/projects/{p}/ideas/{item}/drafts` | Loads the idea's versions (newest first) and restores the current one. |

### Deep-link auto-selection

`autoSelectFromUrlParams()` finds the project in the fetched list and calls
`selectSpecificEntry()`, which runs the normal click path. Because items load
asynchronously, the requested `item_id` is parked on `window.autoSelectItemId`
and applied from inside the items callback after a 300 ms `setTimeout` — one of
three timing-based coordination points in the file (100 ms, 300 ms, 1000 ms).

### How prompt templates are matched to a channel

[`get_prompt_templates()`](../BackEnd/src/prompt.py#L37-L58) joins
`prompts → prompt_tags → channel_tags`: a prompt is offered for a channel when
they share at least one tag. Each row comes back with a JSON `tag_array`.

The browser then splits those tags on `:` into `key:value` groups
([`dynamic-filter.js`](../FrontEnd/src/includes/dynamic-filter.js)), renders one
checkbox dropdown per key, and filters the list client-side — no further server
round trip. Tags without a colon land in a "General Items" group.

### `refreshScreenContent()` — restoring prior state

Guarded on project and item being selected (the channel is not part of the key any
more: an idea has one current draft whichever channel it was written for), it reads
`GET /api/v2/projects/{project_id}/ideas/{item_id}/drafts?limit=50` and:

- puts the newest version's `delta` in the editor body and remembers its `id` as
  `currentVersionId`, the base of the next save or re-prompt;
- rebuilds the History pane by replaying the versions oldest-first;
- restores the dynamic field values, the template selection (retried once after 1 s
  if the prompt list hasn't loaded yet), the pane layout and the LLM from this
  browser's `localStorage` (`aftercare.editor.<project>.<item>`), falling back to the
  version's `template_id` and `llm_id`. These are layout, not drafts, so the server
  no longer stores them (04a §2.3).

## 4. Prompt assembly

This is the least obvious part of the interface and worth stating precisely.

1. **Select a template.** `selectPromptEntry()`
   ([`prompt-window.js:23-42`](../FrontEnd/src/includes/prompt-window.js#L23-L42))
   loads the template text into the Prompt Editor pane and scans it with
   `extractBracedStrings()`
   ([`dynamic-fields.js:86-110`](../FrontEnd/src/includes/dynamic-fields.js#L86-L110)),
   a brace-counting parser that returns the distinct `{Placeholder}` names.

2. **Generate the input fields.** `createContentFields()` renders one
   `<textarea id="field_<Name>">` per placeholder into the *Prompt Input* pane,
   carrying prior values across template switches through the `content_save`
   array (`[{id, value}]`).

   `{Content}` is special-cased: it gets **no** textarea, because it is filled
   from the editor body itself. That is what makes iterative prompting work —
   "rewrite this shorter" style templates feed the current draft back in.

3. **Substitute and submit.** On submit, the *live* Prompt Editor text (the user
   may have edited the template in place) is re-scanned, each `{Name}` is
   replaced with its textarea's value, and the assembled string is sent as
   `instruction`. `{Content}` is the exception: it takes the live editor body as
   semantic HTML from `getLiveQuillHtml()`
   ([`dynamic-fields.js:182-194`](../FrontEnd/src/includes/dynamic-fields.js#L182-L194)).
   HTML rather than plain text because the model is told to reply in the same
   small tag set and its reply comes back through `html_to_delta()` — so bold,
   lists and headings survive each pass of iterative prompting.

## 5. The two write paths

Both buttons write a new **draft version** for the idea through D3 drafting
([`domains/drafting/service.py`](../BackEnd/src/domains/drafting/service.py), routes in
[`api/v2/drafting.py`](../BackEnd/src/api/v2/drafting.py)). Each sends
`base_version_id`, the version the editor's text started from. If another tab or the
user's assistant has saved a newer version since, the server refuses with
**409 `stale_version`** and the editor offers to load the newest one, instead of the
later write silently burying the earlier (DRAFT-FR-007).

```mermaid
flowchart TD
    subgraph browser["Content Editor"]
        SP["Submit Prompt<br/><code>pushPromt2Backend()</code>"]
        SC["Save Content<br/><code>saveContent2Backend()</code>"]
    end

    SP -->|"POST …/ideas/{id}/drafts:revise<br/>{instruction, base_version_id, template_id, llm_id}"| REV["drafting.revise()"]
    SC -->|"POST …/ideas/{id}/drafts<br/>{html, delta, base_version_id}"| SAV["drafting.save_manual()"]

    REV --> VOICE["project voice → system prompt<br/>agent built fresh per request"]
    VOICE --> RUN["prompt() wrapper → model<br/>+ 429 retry/backoff"]
    RUN --> CLEAN["extract_html → restrict_html<br/>→ html_to_delta"]
    CLEAN --> DB

    SAV --> CLEAN2["restrict_html(html)"]
    CLEAN2 --> DB[("draft_versions<br/>(per-user SQLite)")]

    DB -->|"DraftVersion {id, html, delta, origin, …}"| UI["editor body ← delta<br/>History pane ← appended<br/>currentVersionId ← id"]
    DB -.->|"newest version"| WEB["Web idea card, MCP get_draft"]
```

### Submit Prompt → `POST /api/v2/projects/{p}/ideas/{i}/drafts:revise`

- The assembled prompt is the `instruction`. It is wrapped in the HTML-constrained
  prompt from [`prompt.py`](../BackEnd/src/prompt.py), and the **project's voice** is
  layered onto the system prompt (DRAFT-FR-008: the editor used to send none).
- The agent runs with exponential backoff on HTTP 429
  ([`llm.py`](../BackEnd/src/llm.py)).
- The reply is trimmed by `extract_html()`, reduced to the allowed tag set by
  `restrict_html()` (BR-DRAFT-02), converted to a Delta, and stored with
  `origin = "revised"`, the template, LLM and voice ids.
- The new version comes back and **replaces** the editor body.

### Save Content → `POST /api/v2/projects/{p}/ideas/{i}/drafts`

- No model call. The editor sends the live body as HTML (`getSemanticHTML()`) and as
  its Delta; the HTML is restricted to the allowed tags and stored with
  `origin = "manual"`.

> Both paths read the editor through
> [`getLiveQuillContent()`](../FrontEnd/src/includes/dynamic-fields.js) /
> `getLiveQuillHtml()`, never the `.content` Stencil prop, which reflects only
> programmatic writes and so lags whatever the user has typed since.

## 6. Round trip back to Web

The idea card, the editor and an assistant's `get_draft` all read the same thing: the
idea's **newest draft version** (one definition of current, fixing L-06).
`GET /api/v2/projects/{p}/ideas` ([`domains/campaigns`](../BackEnd/src/domains/campaigns/service.py))
carries it as each idea's `generated_content` (HTML, already restricted) with its id
as `draft_version_id`.

Versions are ordered by `created_at` (ISO 8601 with microseconds, UTC) and then by
row order, so two writes within one second still order correctly.

## 7. What gets persisted per interaction

Every Submit or Save appends one row to `draft_versions` (migration 2 in
[`aftercare_platform/db/migrations.py`](../BackEnd/src/aftercare_platform/db/migrations.py)).
It is append-only: nothing is updated in place, and the current draft of an idea is
by definition its newest row.

| Column | Contents |
|---|---|
| `project_id`, `idea_id` | Which idea the version belongs to. Drafts exist only for ideas that exist (BR-DRAFT-01). |
| `channel_id` | The idea's channel when the version was written: metadata, not part of the key. |
| `origin` | `generated`, `revised`, `manual`, `assistant_generated`, `assistant_revised` or `assistant_saved`: recorded, never guessed (L-07). |
| `html` | The draft, restricted to `p, h1–h3, strong/b, em/i, u, s, a[href], br, ul, ol, li, blockquote, code, pre`. |
| `delta_json` | The Quill Delta the editor loads. |
| `template_id`, `llm_id`, `voice_id` | What produced it, when a model did. |
| `instruction` | The prompt of a re-prompt. Stored, never returned by the API. |
| `created_at` | ISO 8601 UTC with microseconds. |

The prompt context the editor used to copy into every row (the editor body as
`content`, the field values, the template text, the pane sizes, `rag_on_off`) is no
longer stored.

**Versions written by an AI assistant** ([mcp.md](./mcp.md), `generate_drafts`,
`revise_draft` and `save_draft`) are the same kind of row with an `assistant_*`
origin, so they appear in **History** and load into the editor like any other.

## 8. Build and deploy relationship

`FrontEnd/` compiles straight into `BackEnd/www/` via the `www` output target in
[`stencil.config.ts`](../FrontEnd/stencil.config.ts), which also copies
`src/includes/` verbatim — including `includes/vendor/`, which holds the
third-party runtime assets (Quill) the page used to pull from CDNs.
`BackEnd` mounts that directory at `/www`
([`main.py:152`](../BackEnd/src/main.py#L152)).

The top bar ends with a static **❓ Help** link to `/www/help/index.html#content-editor`,
the user guide served from `BackEnd/help/`. It opens in the separate `aftercare-help` window,
so the editor tab, its unsaved text and its token are left alone. It is plain HTML with
no script and no protocol change.

The built output is **committed**, and `FrontEnd/` is excluded from the Docker
build — by image-build time the compiled assets already live under
`BackEnd/www/`. So the editor works from a fresh clone with no Node toolchain;
you only run `npm run build` if you change its source.

Two caveats when you do:

- **Both trees have to move together.** `BackEnd/www/` is what FastAPI serves, and
  it is tracked, so an edit to `FrontEnd/src/includes/*.js` that isn't mirrored
  there changes nothing a user sees. Because the output target copies `includes/`
  **verbatim**, a straight file copy is equivalent to a build for those files;
  `index.html` differs only by minification.
- **The build empties `BackEnd/www/` first**, which deletes the tracked
  `BackEnd/www/README.md`. Restore it (`git checkout -- BackEnd/www/README.md`) before
  committing. The help page is unaffected: it lives in `BackEnd/help/`.
- **Bump the `?v=` cache-buster in both `index.html` files** whenever an
  `includes/*.js` file changes — every occurrence, so the bundle moves as a unit.
  It is a hand-maintained timestamp (no hook installs it), and without the bump a
  returning browser can keep serving the old script from cache.

---

## Findings

Defects and rough edges found while tracing the flow that are still open. The
ones fixed during and before this pass — the process-wide content agent, stale
content on Submit Prompt, the JWT in the query string, `/api/set-screen`, the
triplicated auth helpers, the unguarded `updateSelectedLLM()`, the
`String.replace` placeholder substitution and the missing LLM rate limits — have
been removed. Where a fix left something deliberately uncovered, that residue is
recorded below on its own.

### 1. The session cookie is script-readable

The JWT reaches the editor in the URL **fragment** and `captureSessionToken()`
([`auth.js`](../FrontEnd/src/includes/auth.js)) `history.replaceState()`s it out
of the URL as soon as it is copied into the `jwt_token` cookie
(`SameSite=Strict`, plus `Secure` over https). What it cannot be is `HttpOnly`:
every request authenticates with an `Authorization: Bearer` header built in JS,
so the cookie has to stay readable from script.

Closing that means moving the whole API to cookie-based auth — every endpoint's
auth path and every `fetch` call. The exposure that remains is an
XSS-equivalent one; the access-log, `Referer` and browser-history exposure is
gone.

`Secure` is conditional deliberately: set on plain `http://localhost` the
browser drops the cookie and every API call 401s.

### 2. Bootstrap race on deep-link

Auto-selection runs inside the `/api/v2/projects` callback, but the channel and
LLM dropdowns are built by two *independent* fetches.
`setLLMAndChannelSelections()` null-guards and silently no-ops if they haven't
resolved yet.

A deep-linked user can therefore land with no channel selected — which blocks
`refreshScreenContent()` (it requires all three of project, item and channel) and
shows an **empty editor for an item that has history**. Reproducing it needs only
a slow `/api/get-channels/` response relative to `/api/v2/projects`.

### 3. The batch path substitutes with Python's `format_map()` (resolved)

[`prompt.fill_draft_template()`](../BackEnd/src/prompt.py) fills drafting templates.
It replaces every occurrence, doesn't expand `$`, and is no longer strict about braces:
- an unknown `{Name}` is left as written;
- `{{` and `}}` are literal braces;
- a lone `{` or `}`, such as a JSON example typed into a template, falls back to
  replacing only the known plain fields.

Placeholders that use `.` or `[` are refused when a template is saved. Before this, a
user-authored template could raise `KeyError` or `ValueError` and fail its idea.
Editor templates (`{Content}`, `{Additional_Context}`…) still aren't used for batch
drafting, because drafting picks templates by their `platform:` tag
([BackEnd/README.md](../BackEnd/README.md#prompt-template-tags)).

### 4. Dropdown edits rewrite the whole table (resolved)

The project and item dropdowns used to be editable, and every add, rename or delete
sent the whole list back (`/api/persist-projects/`, `/api/persist-items/`), so a stale
tab deleted projects, and items made in the editor had no idea behind them. Since the
v2 refactor's step 4 both are read-only: projects are created, renamed, archived and
deleted one at a time on the Campaign Projects page (`/api/v2/projects`), and the item
list is the project's post ideas.

### 5. Rate limiting is per-replica

The LLM endpoint limits (`AFTERCARE_LLM_RATE_LIMIT=20/minute`,
`AFTERCARE_LLM_BATCH_RATE_LIMIT=5/minute`, keyed by authenticated user via
[`_user_rate_limit_key()`](../BackEnd/src/main.py#L123-L130)) use slowapi's
**in-memory** storage. That is right for the single replica in
`k8s/03-deployment.yaml`, but the counters live in the process — with two
replicas each would allow the full quota. Scaling out needs a shared backend
(Redis) first.

Related, and also uncovered: the Google Fonts stylesheet is still a third-party
request. A stylesheet cannot execute script, and SRI is impractical there
because Google varies the response by user agent.

### 6. History rendering is string surgery on JSON

`appendHistoryDisplay()`
([`dynamic-fields.js:277-284`](../FrontEnd/src/includes/dynamic-fields.js#L277-L284))
concatenates Deltas with `content.slice(1,-1)`, which assumes the content is a
bare `[...]` ops array rather than `{"ops": [...]}`.

This is a load-bearing assumption: it is exactly why `getLiveQuillContent()` must
return `quill.getContents().ops` and not the Delta object. Worth knowing before
"tidying" either function.

### 7. `readOnly=true` at the call sites is an implicit global

[`dynamic-dropdowns.js:98`](../FrontEnd/src/includes/dynamic-dropdowns.js#L98)
and [`:107`](../FrontEnd/src/includes/dynamic-dropdowns.js#L107) call
`new Dropdown(..., res, readOnly=true)`. JavaScript has no named arguments —
that is an assignment expression creating a global `readOnly` variable, whose
value `true` is then passed positionally. It happens to do the right thing, and
reads as though it were intentional syntax.
