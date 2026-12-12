# Using App Aftercare from your AI assistant (MCP)

App Aftercare can be used from an AI assistant such as Claude through the
[Model Context Protocol](https://modelcontextprotocol.io) (MCP). The assistant can catch
you up on your campaigns, help with your surveys, plan a series and draft posts, working
as you, with the access you give it.

**Nothing is ever posted for you**, by the app or by an assistant. Every skill ends at a
finished draft for you to copy to your channel.

The MCP interface is off unless `AFTERCARE_MCP_ENABLED` is set. Docker Compose turns it on;
in Kubernetes the operator does ([deploy-k8s.md](./deploy-k8s.md)).

## What you can ask for

| Skill | Say something like… | Access |
|---|---|---|
| **Catch me up** | "Where am I with my content?" · "What was I working on?" | Read |
| **Find my voice** | "Here are three posts I wrote. Make me a voice." | Generate, Edit |
| **Tell my business story** | "Help me fill in my business survey." | Edit |
| **Find story ideas** | "What stories could I tell?" | Generate |
| **Start a campaign** | "Turn the apprenticeship story into a campaign." | Edit |
| **Plan the series** | "Break this into posts for my channels." · "Add a post about the oven fire." | Generate, Edit |
| **Draft the posts** | "Draft the first three posts in my voice." | Generate |
| **Polish a draft** | "Make post 2 shorter and less salesy." · "Save this version." | Generate, Edit |
| **Check it fits the channel** | "Is this OK for my newsletter?" | Read |
| **Keep track of what I'm working on** | "Star the oven-fire post." · "Unstar the intro." | Edit |
| **From survey to first draft** | "Get me from nothing to a first post." | All three |

## 1. Connecting an assistant

1. In the web app, open **Settings and Tools → 🔌 Connect an AI assistant**.
2. Give the token a name ("Claude on my laptop"), choose what it may do, and pick when it
   expires:
   - **Read**: see your surveys, campaigns, ideas, drafts and voices.
   - **Edit**: save survey answers, ideas, drafts and voices.
   - **Generate (uses AI credit)**: story ideas, post ideas, drafts and voice analysis.
3. Press **Create token**. The token is shown **once**. Copy it straight into your
   assistant's configuration, using the snippet the page gives you.
4. The MCP URL is your API address followed by `/api/mcp`, for example
   `http://localhost:8000/api/mcp` on a Compose install.

The page lists your tokens with when each was last used. **Revoke** stops a token at once.
A user may hold up to 10 live tokens (`AFTERCARE_MCP_MAX_TOKENS_PER_USER`).

### How tokens are kept

- Tokens look like `aca_…`. Only a SHA-256 of each is stored, in the shared database
  ([assistant_tokens.py](../BackEnd/src/assistant_tokens.py)).
- They are accepted at `/api/mcp` only, never by the REST API the web app uses.
- Only a logged-in browser session can create or revoke them, so an assistant can't give
  itself more access.
- A held account ([plugins.md §8](./plugins.md#8-holds-and-redeem-links)) can't use its
  tokens.

## 2. The endpoint

| | |
|---|---|
| URL | `<AFTERCARE_API_URL>/api/mcp` |
| Transport | Streamable HTTP, **stateless**: no MCP session is kept between requests, so a restart between two calls costs the client nothing |
| Auth | `Authorization: Bearer aca_…` only. No cookies, no query-string tokens, and session JWTs aren't accepted. Every failure is the same `401` |
| Code | [`BackEnd/src/mcp_server/`](../BackEnd/src/mcp_server/) |

**Every tool runs as the token's user.** Each tool, prompt and resource goes through one
decorator, `@user_tool` ([context.py](../BackEnd/src/mcp_server/context.py)). It is the
MCP form of `ensure_user_context`. For each call it:

1. checks the token's access;
2. refuses a held account;
3. applies the limits below;
4. pins the call to the token's user, so the tool opens only that user's database;
5. turns any failure into a generic message with a reference id.

A guard test fails if anything in the catalogue skips the decorator.

### One assistant, one account

An assistant token, or an OAuth connection, speaks for exactly one App Aftercare user: the one
who created or approved it. Every call is about that user's data, whatever the
assistant is asked to do. That is enforced in code, not left to the assistant
(CORE-45):

- **The user is pinned for the whole call.** `@user_tool` runs each handler inside
  `db_manager.user_context(user, pinned=True)`. While a pin is set, any attempt to make
  someone else the current user raises `UserContextViolation`, whether through
  `set_current_user()`, a nested `user_context()`, or a direct ContextVar write noticed
  when a database is opened. The current user is checked again after the handler
  returns. A violation fails that one call with the generic error, and logs a
  "user-binding violation" line. The other user's file is never opened.
- **No tool can name a user.** A handler with a parameter such as `user_id`, `username`,
  `email`, `account` or `on_behalf_of` fails to register at start-up
  (`context.FORBIDDEN_PARAMS`), and a test scans the whole catalogue.
- **Another user's ids don't exist.** Every id a tool takes is looked up in the token
  user's own file, so another account's project, idea or voice gets the same "No … with
  that id." as an id that exists nowhere.
- **Credentials don't cross.** Session JWTs aren't accepted at `/api/mcp`, and
  assistant tokens aren't accepted by the REST routes.
- **The assistant is told.** The server instructions and the Agent Skill say there is no
  way to read or change another person's account, so the assistant says so if asked.

**Lists show only what the token allows.** A token without Generate access doesn't see
the generating tools. If it calls one by name anyway, it's refused: "This assistant token
doesn't have Generate access…".

**Limits.**
- Every call counts against `AFTERCARE_MCP_RATE_LIMIT` (120/minute per token).
- Tools that reach an LLM also count against the same per-user limit as the REST route
  they mirror (`AFTERCARE_LLM_RATE_LIMIT`, `AFTERCARE_LLM_BATCH_RATE_LIMIT`). The web app and the
  assistant share one budget.
- The counters live in memory and reset on restart, like the REST ones.

**Errors.** A failed call returns "Something went wrong on the App Aftercare side. Try again in a
moment. (ref 1a2b3c4d)". The detail goes to the server log under that reference. It never
reaches the assistant. Messages written for the user, such as "No idea with that id.",
are passed through as they are.

**Host and Origin.** Requests must use one of our own hosts (from `AFTERCARE_API_URL` /
`AFTERCARE_WWW_URL`, or localhost). A browser `Origin` from anywhere else is refused. That
keeps a web page from driving a local install's endpoint.

**Logging.** One line per call: the tool name, token id (never the token), user id,
outcome and duration. Arguments and results aren't logged, because they hold survey
answers and drafts.

## 3. Tools

### Reading (Read access; no AI credit)

| Tool | What it returns |
|---|---|
| `get_overview` | **Start here.** Starred ideas, recently worked-on ideas, survey status, story ideas, each project's idea/draft counts, the AI model in use (name only), and a next-step hint |
| `get_business_survey` | Your answers as `{question_id: value}` |
| `list_story_ideas` | Your story ideas |
| `list_projects` / `get_project` | Campaign projects; one project's question set, survey answers and voice |
| `list_post_ideas` | A project's ideas in series order. Idea 1 introduces the series. Each shows whether it's starred and has a draft |
| `get_draft` | The latest draft of an idea, as Markdown (default), HTML or text |
| `get_draft_history` | Earlier versions, newest first, labelled generated, revised or saved by hand |
| `list_voices` / `list_channels` | Saved voices; channels with their content types, guidance and max length |

Resources, for clients that browse them: `aftercare://business-survey`, `aftercare://channels`,
`aftercare://voices`, `aftercare://projects/{project_id}` and
`aftercare://projects/{project_id}/ideas/{idea_id}/draft` (Markdown).

### Business survey and story ideas

| Tool | Access | What it does |
|---|---|---|
| `get_business_survey_questions` | Read | The 4 pages of questions, with types, options, which are required, and your current answers |
| `save_business_survey_answers` | Edit | Saves some answers and **merges** them into what's there. One wrong answer and nothing is saved; the problems are listed. Returns what's still unanswered |
| `generate_story_ideas` | Generate (one AI call) | 3–5 story ideas from your **saved** survey. It replaces your current story ideas, so it refuses until called with `confirm_replace: true`. The survey must be complete. A failed or unreadable reply leaves your old ideas in place |

The questions come from the same YAML files the web app uses
(`AFTERCARE_QUESTION_SETS_LOCATION`, by default Web's own `question-sets/`).

### Campaign projects

| Tool | Access | What it does |
|---|---|---|
| `list_question_sets` | Read | The question sets a project can use, and what each is for |
| `create_project` | Edit | A new project, usually from a story idea with **Generated Story**, which pre-fills its survey from your business survey and the idea. It adds one project and changes no other |
| `get_project_survey_questions` | Read | A project's questions, page by page, with current answers |
| `save_project_survey_answers` | Edit | Merges answers in. A channels question takes your enabled channel names. One wrong answer and nothing is saved |
| `set_project_voice` | Edit | The voice a project's drafts are written in, or `null` for the house style |

The web app now creates projects the same way (`POST /api/v2/projects`), instead of
resending the whole project list. Before, two tabs, or the web app and an assistant,
could each delete the other's new project.

### Post ideas

| Tool | Access | What it does |
|---|---|---|
| `generate_post_ideas` | Generate (one AI call) | A series of post ideas for the project's channels, from the saved surveys. Idea 1 introduces the series. **It replaces** the project's ideas (and their stars). Drafts stay in history. It refuses without `confirm_replace: true` when ideas exist |
| `add_post_idea` | Edit | One more idea, on one of your enabled channels, last or at a position. Position 1 needs `replace_introduction: true` |
| `update_post_idea` | Edit | Changes some fields; the draft, history and star stay attached |
| `delete_post_idea` | Edit | Shows what it would delete; deletes only with `confirm: true`. Draft history is kept |
| `set_post_idea_star` | Edit | Stars or unstars an idea: the same ⭐ as the web app's idea cards and **🔥 Hot List** |

### Drafts

| Tool | Access | What it does |
|---|---|---|
| `generate_drafts` | Generate (one AI call per idea) | Drafts up to 3 ideas per call (`AFTERCARE_MCP_MAX_DRAFTS_PER_CALL`) from each channel's drafting template, in the project voice, and reports progress after each. One failure doesn't stop the rest. Counts once against the batch limit, like the web app's 🚀 Generate Content |
| `revise_draft` | Generate (one AI call) | Re-prompts the latest draft with your instruction, as the Content Editor's re-prompt does: the channel's editor template, with `{Content}` set to the draft and `{Additional_Context}` to the instruction |
| `save_draft` | Edit | Saves your own text as the newest version, without AI. Markdown, or HTML reduced to the same safe tags |

Every version lands in the Content Editor's **History** pane, and the idea card shows the
newest. **Nothing is posted.**

Why 3 per call: ideas are drafted one after another, and each can take up to
`AFTERCARE_LLM_REQUEST_TIMEOUT` (180s). A call has to finish inside the ingress read timeout
(240s) and the assistant's own timeout. Raise the cap only together with those.

### Voices

| Tool | Access | What it does |
|---|---|---|
| `analyse_writing_samples` | Generate (one AI call) | Turns 300–20,000 characters of your own writing into a suggested voice prompt. Saves nothing, and the samples are never stored or logged |
| `save_voice` / `update_voice` | Edit | Keep a voice, or change its name or prompt. Deleting voices stays in **🎤 Find your voice** |

Never returned: the prompts sent to the AI (they contain your whole survey), template
text, LLM keys, URLs or model names. Drafts are capped at 50,000 characters and lists at
200 entries, with a `truncated` flag.

## 4. Guided workflows and the Agent Skill

Each skill is also offered as an MCP **prompt**, which most clients show as a command,
so you can pick "Plan the series" and the assistant walks you through it in the right
order:

`catch_me_up`, `find_my_voice`, `tell_my_business_story`, `find_story_ideas`,
`start_a_campaign`, `plan_the_series`, `draft_the_posts`, `polish_a_draft`,
`survey_to_first_draft`.

- **What they contain.** A prompt carries the steps, where to stop and ask you, and the
  rules (nothing posted, your own words, ask before replacing).
- **What they leave out.** They include your project and idea *names*, never your
  answers or drafts; the assistant reads those through tools.
- **Access.** If your token lacks the access a workflow needs, the prompt says so at the
  start.

The same text is packaged as an **Agent Skill** in
[`examples/agent-skill/`](../examples/agent-skill/) (Apache-2.0), downloadable from
**🔌 Connect an AI assistant**. Both are generated from
`BackEnd/src/mcp_server/workflows/*.md`. After editing those, run
`uv run --project BackEnd python scripts/build_agent_skill.py`. A test fails if the
committed skill is stale.

## 5. Trying it end to end

A manual check against a Compose install (`AFTERCARE_MCP_ENABLED` is on there by default):

1. In the web app, create a token with all three kinds of access on **🔌 Connect an AI
   assistant**. Add it to Claude Code with the command the page shows, or to another
   assistant with the JSON snippet.
2. Ask "catch me up". It should list nothing, and suggest starting with the business
   survey.
3. Go through the skills in the table above, in order. After each one, reload the web
   app and check the result is where the web app would have put it:
   - survey answers on **📝 Business Survey**;
   - projects under **📁 Campaign Projects**;
   - ideas on the project page, with ⭐ for starred ones, and on the **🔥 Hot List**, whose two tables are the same starred and recent lists "catch me up" returns;
   - drafts on the idea cards and in the Content Editor's **History**;
   - voices in **🎤 Find your voice**.
4. Star an idea in the web app, then ask "what was I working on?". The assistant should
   lead with it.
5. Create a second token with Read access only. The assistant should see only the
   reading tools. Asking it to draft should get the "doesn't have Generate access" reply.
6. Revoke the first token. The assistant's next request should fail to authenticate.

## 6. Signing in with OAuth

Some assistants can't be given a token. claude.ai custom connectors, for example, only
connect by signing in. For those, an operator turns on `AFTERCARE_MCP_OAUTH_ENABLED`, which
needs `AFTERCARE_WEB_URL` and, in Kubernetes, the `/oauth` and `/.well-known/oauth-*`
ingress paths. Then:

1. Add `<AFTERCARE_API_URL>/api/mcp` as a connector in the assistant.
2. The assistant opens App Aftercare's web app. Log in if you aren't already. A consent screen
   shows the assistant's name, where it will return to, and what it will be able to do.
3. **Allow** connects it. **Deny** refuses. Either way, press **Return to …** to go back
   to the assistant.
4. The connection appears on **🔌 Connect an AI assistant** marked "(signed in)". Revoke
   it there like any token.

How it works ([mcp_oauth.py](../BackEnd/src/mcp_oauth.py)):
- **The flow.** OAuth 2.1 authorization code with PKCE (S256), public clients only.
  Clients are identified by a Client ID Metadata Document (an https URL) or by
  registering at `/oauth/register`.
- **Tokens.** An access token lasts 1 hour. Its refresh token is replaced on every use,
  and presenting an old one again ends the connection. Codes last 60 seconds, work
  once, and are stored only as hashes.
- **Who approved.** Web asks BackEnd to issue the code with your session token, so
  BackEnd knows who approved from the same proof every route uses. It never sees your
  password, and Web never sees the code verifier. The consent screen names the account
  ("Signed in as …") the assistant will get.
- **One connection, one user (CORE-45).** A connection is a family of tokens: the code,
  then each access and refresh token. Every one belongs to the user who approved it. A
  family found holding another user's row is revoked as a whole, and the client gets
  `invalid_grant`.
- **Registered clients have one owner.** A client registered at `/oauth/register` (one
  per assistant install) belongs to the first user who approves it. Anyone else sees
  "This assistant was set up for a different App Aftercare account. Connect it again from your
  assistant." A client named by a metadata-document URL (claude.ai, for example) is the
  same URL for every user, so it has no owner. Each user who approves it gets a separate
  connection, and revoking one doesn't touch the others.
- **Metadata fetches.** Fetching a client's metadata document is held to strict rules:
  https on port 443 only, public addresses only, no redirects, 5 seconds, 64 KB.

## What this doesn't do

- It never posts, schedules or sends content anywhere.
- It doesn't expose LLM keys, channel or prompt-template editing, or account settings.
  Those stay in **⚙️ Config Manager**.
- A stolen token works until it expires or is revoked. Treat it like a password.
