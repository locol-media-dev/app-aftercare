# How to use App Aftercare

App Aftercare turns what you already know — your business, your expertise, your hobbies —
into posts for your channels (Reddit, LinkedIn, Facebook, X, a blog, a newsletter, or
your own), written in your voice. You get there in four stages: you tell the
app about your business, it brainstorms **stories** worth telling; you pick one story
and turn it into a **project**, it brainstorms the individual **posts** that make up
that story; then it drafts each post and hands you an editor to finish it.

<!-- help:omit -->
The app runs at `http://localhost:8501` — see [deploy-local.md](deploy-local.md) to
get it started, or [deploy-k8s.md](deploy-k8s.md) for a cluster deployment. The final
stage opens in a separate editor page; [content-editor-flow.md](content-editor-flow.md)
covers that in detail.
<!-- /help:omit -->

Every screen has a **❓ Help** button at the top right. It opens this guide at the
section about that screen, in its own window, so whatever you were doing stays as it
was.

---

## Table of contents

- [1. Getting started](#1-getting-started)
- [2. Stage 1 (optional) — Find Your Voice](#2-stage-1-optional--find-your-voice)
- [3. Stage 2 — The Business Survey](#3-stage-2--the-business-survey)
- [4. Stage 2b — Brainstorming stories](#4-stage-2b--brainstorming-stories)
- [5. Stage 3 — The Project Survey](#5-stage-3--the-project-survey)
- [6. Stage 3b — Brainstorming the topics within your story](#6-stage-3b--brainstorming-the-topics-within-your-story)
- [7. Stage 3c — Generating the content](#7-stage-3c--generating-the-content)
- [8. Stage 4 — The Content Editor](#8-stage-4--the-content-editor)
- [9. Settings and tools](#9-settings-and-tools)
- [10. My Apps (when your installation has scanners)](#10-my-apps-when-your-installation-has-scanners)
- [11. Quick reference](#11-quick-reference)

---

<a id="getting-started"></a>

## 1. Getting started

The landing page greets you with **"Your app deserves a life after *launch.*"** and two tabs:
**🔐 Login** and **📝 Register**. Register once with a username, email and password,
then log in. Everything you create is private to your account.

What you might see when signing up or logging in:

| You see | It means |
|---|---|
| **User registered successfully** + "Please login with your new credentials" | Done, so log in. |
| **Registration was not completed** + a list | Fix each item (a taken username, an email that isn't an address, a password that's too short or too long, or on a hosted deployment another password rule) and submit again. The form shows the allowed password length under the field. Your username and email stay filled in; the passwords are cleared. |
| **Account created** + one or more messages | The account exists but isn't ready yet. Do what each message says, for example click the link in the email you were sent, or wait for your place on a waitlist. Logging in won't work until then. |
| **Your account isn't ready yet** (at login) | The same thing, shown when you log in with the right password before it's ready. |
| **Registration failed. Please try again later. (ref: …)** | Something went wrong on the server. Quote the reference if you report it. |
| **Too many attempts** | Wait a while; sign-ups and logins are rate-limited. |

<a id="links-in-emails"></a>

**Links in emails.** If a hosted deployment emails you a link (for example to verify
your address), opening it brings you to this page with **"You opened a link from an
email."** and a **Continue** button. Press it, and the page says either **"Done — you
can log in now"** or what is still outstanding. A link works once and expires; a used
or old one says **"This link is invalid or has expired."**, and if you've already used
it, just log in. Opening a link doesn't log you in.

The extra press is deliberate. Some workplace email systems open links before you do,
to check them for malware. Without the button, that check could use up your link.

**Need the email again?** When logging in shows "Your account isn't ready yet" for
something with a link, there's a **Send the link again** button. It sends a fresh link
to your address (shown partly hidden, e.g. a•••@example.com), and the old one stops
working. You can ask a few times a day.

If you're signed out in the middle of a session with **"Your account needs attention
before you can continue"**, log in again to see what's needed.

<a id="home"></a>

Once you are in, the home page shows **"Welcome back, *username*!"** followed by
**Your workflow** — four cards describing the stages:

| | Stage | Badge | Button |
|---|---|---|---|
| **STAGE 1** | Find Your Voice | *Optional* | **🎤 Try Find Your Voice** |
| **STAGE 2** | Business Survey | *Recommended start* | **📝 Start Business Survey** |
| **STAGE 3** | Campaign Projects | | **🎯 Open Campaign Projects** |
| **STAGE 4** | Content Editor | *Unlocks later* | *(no button)* |

Stage 4 has no button because it opens from inside a Campaign Project once you have
generated content for an idea. See [section 8](#8-stage-4--the-content-editor).

If you'd rather pick up where you left off, you can have the **🔥 Hot List** open
instead of this page each time you log in (see [Your Hot List](#hot-list)).

<a id="sidebar"></a>

### The sidebar

The sidebar is your real navigation and stays with you everywhere. From the top:

- **🏠 Home** — back to the stage overview.
- **🔥 Hot List** — opens your Hot List: the ideas you've starred and the ones you
  worked on last (see [Your Hot List](#hot-list)). Under it, every idea you've starred,
  from all your projects, as "⭐ idea · project". Click one to jump straight to it.
- **App Management** — **🧩 My Apps** (see [My Apps](#my-apps)). This heading is there
  only if your installation has scanners.
- **Content Management**:
  - **📝 Business Survey** — expands to the four survey pages, so you can jump straight
    to one.
  - **📁 Campaign Projects** — lists your projects; each expands to show its
    **💡 ideas** (**⭐** for the ones you've starred). Two small buttons sit beside the
    heading: **➕** to add a new project and **🔄** to refresh the list.
- **Settings and Tools** — **⚙️ Config Manager** and **🎤 Find your voice**.
- **❓ Help** — opens this guide in its own window. The **❓ Help** button on each
  screen opens it at the section about that screen.
- **Buttons added by your provider.** Some installations add buttons beside **❓ Help**,
  such as a way to send feedback. Each opens a short form over the screen you're on, so
  nothing you've typed is lost. The form says what is sent and to whom.

> **Before you press any "Generate" button**, make sure an LLM is configured under
> **⚙️ Config Manager → 🤖 LLMs**. Every AI step in this guide depends on it.

---

<a id="find-your-voice"></a>

## 2. Stage 1 (optional) — Find Your Voice

Skip this if you are in a hurry; you can come back to it any time.

A **voice** is a description of how someone writes, saved under a name. Pick one on a
campaign project and every draft for that project is written in that style instead of a
generic AI tone.

There are two ways to make one: let the AI describe your writing from samples, or
write the description yourself.

**From your own writing:**

1. Open **🎤 Find your voice** from the sidebar.
2. Under **🔍 Analyse your writing**, paste two to five things you've written into
   **Paste some things you've written**: posts, emails or articles, on any channel,
   separated by a blank line. You need at least a few paragraphs (300 characters), and
   at most about 20,000.
3. Press **Analyse Voice**. The AI that's in use for generation reads the samples and
   returns a **Recommended Voice Prompt**. Read it and change anything that doesn't
   sound like you.
4. Give it a **Voice Name** and press **💾 Save Voice**. What you pasted isn't stored,
   only the voice you save.

**By hand:**

1. Open **🎤 Find your voice** from the sidebar.
2. Under **✍️ Create a voice**, give it a **Voice Name** and write the **Voice Prompt** —
   instructions to the AI about how the writing should sound. The more specific, the less
   generic the drafts. Worth covering:
   - sentence length and structure — short and punchy, or long and layered?
   - tone — dry, earnest, sarcastic, warm, detached?
   - humour — none, dry wit, self-deprecating, absurd?
   - vocabulary — plain, technical, slangy? Any words you would never use?
   - punctuation habits — caps for emphasis, ellipses, emojis, exclamation marks?
   - anything it should **never** do (marketing language and exclamation marks are the
     usual offenders).
3. Press **💾 Create Voice**. It appears under **Saved Voices**, where you can **✏️ Edit**
   it, copy it with **📋 Save as New**, or **🗑 Delete** it.
4. Use it: open a campaign project, and pick it in the **🎤 Voice** dropdown beside
   **🚀 Generate Content** (see [Stage 3c](#7-stage-3c--generating-the-content)).

Keep a few voices around — one for how you write, one for a more formal register — and
switch between them per project.

---

<a id="business-survey"></a>

## 3. Stage 2 — The Business Survey

This is where most people start. The Business Survey is the foundation for
*everything* the AI writes for you, and you only fill it in once.

Open **📝 Business Survey** from the sidebar. The page is titled
**🚀 Business Content Discovery Tool** and runs across four pages.

### Working through the pages

A **Survey Progress: N of 4** line and progress bar sit at the top. At the bottom of
each page you get:

- **💾 Save Page** — saves your answers so far without moving on. Use it liberally.
- **⬅️ Previous** / **Next ➡️** — move between pages. **Next ➡️** checks the required
  fields first and refuses to advance until they are filled, naming the ones still
  blank: *"Please answer these required questions before proceeding: …"*

Required questions are marked with a **\*** next to the question, and a line under each
page heading tells you which way that page runs — either *"Questions marked \* are
required — everything else is optional"* or *"All questions on this page are optional"*.
- **💾 Save Business Survey** — replaces **Next ➡️** on the last page and completes
  the survey.

> **You get one business survey per account.** Saving replaces whatever was there
> before rather than adding a second one. Coming back later reloads your answers so
> you can edit and re-save them.

<a id="business-survey-page-1"></a>

### Page 1 — 🏢 Basic Business Information

*"Let's start with the fundamentals about your business."*

| Question | Required |
|---|---|
| What is your business name? | ✅ |
| What does your business do? | ✅ |
| What industry are you in? — a dropdown of 15 industries (SaaS/Technology, Healthcare, Manufacturing, Consulting, E-commerce, Finance, Education, Real Estate, Marketing/Advertising, Legal Services, Food & Beverage, Retail, Construction, Non-profit, Other) | ✅ |
| Please specify your industry — appears only if you chose *Other* | |
| Who is your target audience? — demographics, job titles, company sizes, pain points | ✅ |
| What are your main products or services? — list 3–5 | |
| What makes you different from competitors? | |

<a id="business-survey-page-2"></a>

### Page 2 — 🎯 Goals & Strategy

| Question | Required |
|---|---|
| What are your primary business goals? — pick any of Brand Awareness, Lead Generation, Thought Leadership, Customer Retention, Sales Growth, Market Education, Community Building, Product Launches, Recruitment, Investor Relations | ✅ |
| What topics does your audience care about most? | |
| What type of content performs best for you currently? | |
| Who are your main competitors? | |
| What industry publications, influencers, or thought leaders does your audience follow? | |

The goals you tick here come back later — each generated post idea is tagged with the
business goal it serves.

<a id="business-survey-page-3"></a>

### Page 3 — 💡 Skills & Expertise

Nothing on this page is required.

| Question | Required |
|---|---|
| What are your primary areas of professional expertise? | |
| How many years of experience do you have in your field? — a range from *Less than 1 year* to *20+ years* | |
| What technical skills, tools, or methodologies do you use regularly? | |
| What credentials, certifications, or training do you hold? | |
| What specific problems have you solved that your customers typically struggle with? | |
| Do you have a unique process, framework, or methodology you use? | |
| What common mistakes do you see others in your industry make? | |

<a id="business-survey-page-4"></a>

### Page 4 — 🎨 Hobbies & Interests

Nothing on this page is required either.

| Question | Required |
|---|---|
| What are your personal hobbies or interests outside of work? | |
| What sports, fitness, or outdoor activities do you enjoy? | |
| Do you have any creative hobbies? | |
| What topics do you love learning about in your personal time? | |
| Are you part of any hobby communities, clubs, or groups? | |
| Have any of your hobbies influenced how you run your business or think about your work? | |
| Which of your hobbies or interests do you think your target audience would relate to? | |

> **Why does it ask about hobbies?** Because online communities reward people, not brands. Pages
> 3 and 4 — your expertise and your interests — are the two pages the story brainstorm
> actually reads, along with your business name, industry and audience. Everything
> else shapes the posts later. One-line answers on these two pages produce generic
> stories; specific ones ("I restore vintage bicycles", "I've made every mistake in
> the book migrating legacy CRMs") produce stories worth reading. Nothing on either
> page is required, so you *can* click straight through — but these are the two pages
> worth slowing down for, and skipping them is what makes the brainstorm bland.

---

<a id="story-ideas"></a>

## 4. Stage 2b — Brainstorming stories

**Where to find it:** the bottom of the **fourth** survey page — 🎨 Hobbies &
Interests — and nowhere else. Scroll past the navigation buttons to the section headed
**📖 Generate Story Ideas**:

> *Use your skills and hobbies to generate personal story ideas for your target audience.*

Press **✨ Generate Story Ideas**. The AI reads your business identity plus your
Skills and Hobbies answers and comes back with **three to five story ideas**.

### What a story idea contains

Each idea appears as an expandable **📖 *Story title*** panel:

- **Angle** — how to frame the story as a personal narrative rather than a pitch.
- **Why relevant** — why your target audience will care about it.
- **Post topics** — three topics that break the story into a series. Each has a note on
  how it relates to the story, the **channel** it fits best (one of your enabled
  channels), and **communities** on that channel that might be interested.
- **Emotion** — whether the story is meant to Inspire, Educate or Entertain.
- **Source** — whether it came from one of your skills or one of your hobbies.

### Two things to know before you press the button again

1. **Regenerating replaces everything.** Pressing **✨ Generate Story Ideas** a second
   time discards the whole previous set. If a story is worth keeping, turn it into a
   project first (below). Your saved ideas reload automatically the next time you open
   the page, so you do not need to regenerate just to see them.

2. **The "Post topics" are suggestions, not selections.** They exist to show
   you what a series built on this story could look like — they are read-only, you
   cannot tick or edit them, and they do **not** carry into the project you create.
   The actual list of posts is generated separately in
   [Stage 3b](#6-stage-3b--brainstorming-the-topics-within-your-story), from the
   project survey. Read them as a preview of the shape of the series, then let them go.

### Picking a story

Press **🚀 Create Project** inside a story's panel. That creates a Campaign Project
named after the story, using the **Generated Story** question set, pre-filled with:

- a summary of your business survey answers, and
- the story's angle and why-relevant text as the skill content for the project.

You will see *"✅ Project '…' created! Open the Projects page to continue."* The
project now appears under **📁 Campaign Projects** in the sidebar.

You can create projects from several stories — one story, one project.

**🗑️ Clear Story Ideas** just hides the list from the page; it does not delete
anything, and the ideas come back when you return.

---

## 5. Stage 3 — The Project Survey

A **Campaign Project** is one story being turned into a series of posts. Each project
has its own survey, its own ideas, and its own drafts.

<a id="project-create"></a>

### Two ways to create one

- **From a story** — the **🚀 Create Project** button in Stage 2b. The project arrives
  pre-filled; you just review it.
- **From scratch** — press **➕** beside **📁 Campaign Projects** in the sidebar. The
  **➕ Create New Project** panel asks for a **Project Name:** and a **Question Set:**,
  then **Create Project** (or **Cancel**).

### Choosing a question set

The question set decides which questions the project survey asks you. **It is fixed
when the project is created** — pick deliberately.

| Question set | What it asks | Use it when |
|---|---|---|
| **Generated Story** | One page, **📝 Generated Story**, with two large fields: **Business Survey Summary** and *"What is the skill content that we are addressing in this project"* | The project came from **🚀 Create Project**. Both fields arrive filled in — read them, sharpen them, add anything the survey missed. |
| **Tell your story** | One page, **📖 Business Story**, eight questions: how you started the business, who your audience is and why, the moment you decided it was worth pursuing, why nobody had solved it well before, the challenges you solve (as a detailed list), what surprised you talking to users, *"Are there specific ideas you would like separate posts to cover?"*, and *"Which channels should this project's posts go to?"*, a pick-list of your enabled channels (leave it empty for all of them) | You already have the narrative in your head and want to write it out directly. The "specific ideas" question is powerful — each idea you list becomes its own post, so write one paragraph per idea with the title as the first sentence. |
| **Default Question Set** | Five pages, nineteen questions: **💝 Emotional Connection & Motivation**, **🎯 Untapped Angles & Positioning**, **👥 Audience Insights & Expansion**, **⏰ Cultural Moments & Timing**, **✨ Unique Differentiators** | You want a full strategic pass on a campaign rather than a single story. |

<a id="project-survey"></a>

### Working through it

The mechanics mirror the Business Survey: a **Strategic Discovery Progress: N of M**
bar, **💾 Save Page**, and **⬅️ Previous** / **Next ➡️**. On the last page,
**Next ➡️** is replaced by **🎯 Complete Discovery & Generate Insights**, which saves
your answers and takes you to the insights page described next.

Required and optional questions work exactly as they do in the Business Survey:
required ones carry a **\***, and a line under each page heading says which way that
page runs. As shipped, none of the three question sets marks anything required — every
page reads *"All questions on this page are optional"* and nothing blocks **Next ➡️**.
Answer as much as you can anyway; the strategic insights and the brainstorm are only
as good as what you put in.

Selecting a project in the sidebar later reopens it with its own answers intact.

---

<a id="post-ideas"></a>

## 6. Stage 3b — Brainstorming the topics within your story

You land on the insights page after **🎯 Complete Discovery & Generate Insights**, and
whenever you reopen a project whose survey is already done.

### Reviewing your answers

The page opens with a **🎯 Project Survey** section and an **✏️ Edit Project Survey**
button that takes you back into the questions. Below it, one tab per survey category
groups your answers; expanding a question shows **Your Response:** alongside
**Potential Campaign Angles:** — quick suggestions generated locally from your answer
to help you spot what you have not said yet. These are prompts for your own thinking,
not AI output.

### Generating the posts

Under the tabs:

> *Send your strategic insights to the AI brainstorm engine for campaign development
> recommendations.*

Press **🚀 Generate Strategic Campaigns**. The AI reads both surveys — your business
survey *and* this project's answers — and returns the list of posts that make up your
series, under the heading **🎯 Project Post Ideas**.

**The first idea is always an introduction to the series.** That is deliberate: it
sets up the story so the posts that follow have context.

Each idea carries five fields:

| Field | What it is |
|---|---|
| **Title** | The post's working headline |
| **Description** | What the post covers and how it should be approached |
| **Content Type** | The kind of post, chosen from your channels' content types (story, discussion, how-to, thread…) |
| **Platform** | One of your enabled channels. The AI only uses the channels the project picked, and an idea naming anything else is moved to the first of them, with a note in its description |
| **Goal** | Which of your business goals from the survey this post serves |

### Working with the ideas

Every idea is a card with a **View Details** panel and these controls:

- **☆ / ⭐** — beside the title. Star the ideas you're working on: one click and it's
  saved. Starred ideas are listed together on the **🔥 Hot List** and under it in the
  sidebar, and an AI assistant connected to App Aftercare sees them first when you ask it to
  catch you up.
  Click **⭐** again to unstar. Deleting an idea, clearing the project or generating
  the ideas again removes their stars, since those ideas are gone.
- **✏️ Edit** — opens **✏️ Edit Idea**, where all five fields are editable, with
  **💾 Save Changes**, **❌ Cancel** and **🗑️ Delete**. You must save or cancel before
  navigating away — the app will stop you with
  *"⚠️ Please save or cancel your idea edits before navigating."*
- **🧠 Brainstorm Content Snippet** — inside the edit panel. Type a free-form
  **Brainstorming Prompt** (for example *"Suggest 5 headline variations for this
  campaign idea"*) and the AI answers in the context of that specific idea. Every
  answer is kept under **Previous Content Snippets** with its prompt and timestamp, so
  you can try several angles and compare. A **🎤 Voice** dropdown sits above the button —
  it is the same project-wide selection used by **🚀 Generate Content**, so changing it
  here changes it there too.
- **➕ Add Campaign Idea Manually** — a form (Title, Description, Content Type,
  Platform, Goal) for a post the AI missed. It joins the list as an equal. Platform and
  Content Type are pick-lists built from your channels, so a typo can't create an idea
  no template matches.
- **🗑️ Clear Strategic Response** — deletes every idea in this project. Unlike
  **🗑️ Clear Story Ideas** in Stage 2b, this one really removes them.

Refine the list until it reads like a series you would actually want to publish, then
move on.

<a id="hot-list"></a>

### Your Hot List

**🔥 Hot List** in the sidebar opens one screen with two tables, across all your
projects. They're the same two lists an AI assistant connected to App Aftercare gets when you
ask it to catch you up.

- **⭐ Starred** — every idea you've starred, the most recently starred first.
- **🕒 Recently worked on** — the ideas whose drafts you worked on last: a draft
  generated, a re-prompt or a save in the Content Editor. Starred ideas aren't repeated
  here. An idea with no draft never shows up here, so star it if you want to keep it in
  view.

Each row shows the idea, its project, its channel, whether it has a draft (✅) and when
you last worked on it. **Open** takes you to the idea in its project, and
**📝 Editor** (once there's a draft) opens it in the Content Editor.

Click **⭐** on a starred row to unstar it, or **☆** on a recent row to star it. Either
one is saved straight away, and the idea moves to the other table. An unstarred idea
only stays on the screen if it's one of your most recent drafts. **🔄 Refresh** reloads
both tables, for example after starring something from your assistant.

**Open the Hot List when I log in** — switch this on and the Hot List, not the home
page, opens each time you log in. **🏠 Home** in the sidebar still takes you home.
Switch it off to go back to the home page. The choice is saved with your account, so it
applies on any device.

---

<a id="generating-content"></a>

## 7. Stage 3c — Generating the content

Each idea card has a **Generate Content** checkbox. Tick the ideas you want drafted —
a running count appears at the bottom, *"✅ N idea(s) selected for content
generation"* — then press **🚀 Generate Content** under **🚀 Content Generation**.

Above the button sits a **🎤 Voice** dropdown listing every voice you saved in
[Stage 1](#2-stage-1-optional--find-your-voice), plus **— No voice —**. Whatever you
pick is written into the AI's instructions for every draft in the batch, so they come
out in that style rather than the house default. The choice is remembered against the
project: it survives a reload and applies to the brainstorm panel too. Leave it on
**— No voice —** for the neutral tone.

Some notes:

- Each selected idea is written separately, so a batch of ten takes roughly ten times
  as long as one. Start with one or two to see whether the output is what you expected.
- **A maximum of 25 ideas can be generated in one batch.** Select fewer and run it
  twice if you have more.
- The prompt template used is chosen by the idea's **Platform**.
- A voice changes *how* a draft reads, not what it is about or its format — the platform's
  prompt template still decides that.

When it finishes, each card gains a **🤖 Generated Content** section with the draft,
a note of which template was used, and a timestamp. If a draft failed you get
**⚠️ Generation Error** with the reason instead — fix the cause and generate that idea
again.

Two more buttons close out the section: **🔄 Refresh Content** re-reads the drafts
(useful after editing in the Content Editor) and **🗑️ Clear Selection** unticks
everything.

---

<a id="content-editor"></a>

## 8. Stage 4 — The Content Editor

Once an idea has generated content, a **📝 Content Editor** button appears on its card.
That is what *"Unlocks later"* on the Stage 4 home card means — the editor has nothing
to open until a draft exists.

The button opens the editor in a new page, already loaded with that draft. It gives
you a **Content Editor** pane for the text itself, plus **Prompt Input**, **History**
and **Prompt Editor** panes. **Submit Prompt** re-prompts the AI to rework the draft;
**Save Content** saves what you have. Saved work flows back to the idea card in the
project, so **🔄 Refresh Content** will show your edited version.

Its **❓ Help** link, at the end of the top bar, opens this section in the help
window without disturbing the draft.

<!-- help:omit -->
The editor is documented in full in
[content-editor-flow.md](content-editor-flow.md).
<!-- /help:omit -->

There is no publishing step — you copy the finished post to your channel yourself.

---

<a id="settings"></a>

## 9. Settings and tools

**Settings and Tools → ⚙️ Config Manager** opens the **⚙️ Configuration Manager**
with three tabs:

- **🤖 LLMs** — the models available to the app and their API keys (masked after the
  first save). **At least one must be configured before any Generate button works.**
  - One row is marked **(in use)**. It writes your story ideas, post ideas, drafts,
    content snippets and voice analysis.
  - Press **✅ Use for generation** on another row to switch. Until you do, **App Aftercare
    Default** is in use. If you delete the row in use, the page says so and goes back
    to App Aftercare Default.
  - The Content Editor's LLM dropdown starts on the row in use, and you can still pick
    another for a single re-prompt.
- **📺 Channels** — the platforms content can be written for. Each channel has:
  - a **description**;
  - the **content types** it takes (for example story, discussion, how-to);
  - **writing guidance**, which is passed to the AI whenever it writes for that
    channel;
  - an optional **max length**;
  - **tags**;
  - an **Enabled for new ideas** switch. A disabled channel isn't offered for new
    ideas, but ideas already written for it still draft.

  Renaming a channel can strand ideas that still use the old name, and the page warns
  you when that could happen.

  A new account starts with six channels, each with its own drafting template:
  - **social:** Reddit, LinkedIn, Facebook and X;
  - **owned:** Blog and Newsletter.

  Their tags drive the Content Editor's template list. A channel tagged `Social`
  offers the general social templates (First-person Narrative, Open Ended Question)
  plus its own, and an `Owned` channel offers the long-form ones. Nothing is ever
  posted for you on any of them.
- **📝 Prompts** — the prompt templates used when drafting content. A template tagged
  `platform:<channel>` drafts ideas for that channel. Ideas for a channel with no
  template of its own use the generic `platform:*` template, and their draft is marked
  "(generic)".

**🎤 Find your voice** is the same tool as [Stage 1](#2-stage-1-optional--find-your-voice),
reachable at any time — create, edit and delete the voice profiles your projects write in.
You can analyse pasted samples there as well as writing voices by hand.

**🔌 Connect an AI assistant** appears when your installation has it switched on. It
lets an assistant such as Claude do all of the above with you in conversation: catch you
up on what you've starred and worked on lately, interview you for your surveys, plan a
series, and draft and polish posts.
- **Tokens.** Create a token there, name it, and choose what it may do: Read, Edit, and
  Generate, which uses AI credit. It's shown once. Revoke it at any time.
- **The skill.** The page also offers a skill you can download, which teaches the
  assistant the steps.
- **Nothing is posted** by an assistant either.
- **Only your account.** An assistant works only on the account that connected it. It
  can't see or change anyone else's, whatever it's asked.

The details are in the MCP guide (`docs/mcp.md`).

**👤 Account** is your account's own page. Each change asks for your password again.
- **Change your password** or **your email**. Other devices stay signed in until their
  session ends (a day at most).
- **Download your data**: everything stored for your account, as one JSON file. Your
  surveys, story ideas, projects, ideas, drafts, voices, channels, templates and LLM
  settings are all there; API keys are hidden.
- **Delete your account**: it and everything in it go for good, and you're signed out.
  Download your data first if you want to keep it. Your username stays reserved, so
  nobody else can sign up with it.

---

<a id="my-apps"></a>

## 10. My Apps (when your installation has scanners)

**🧩 My Apps** is for the apps you're building. Describe an app once, then turn on
checks (scanners) that look at its code and its running site. It appears at the top of the
sidebar only when your installation has a scanner plugin. Without one there's no My
Apps, and nothing else changes.

### Adding an app

Click **➕** beside **🧩 My Apps** in the sidebar, or **➕ Add an app** on the page. The
App survey has three short pages:

1. **🧩 About the app.** Only the name is required. The rest (what it does, what it's
   built with, the framework, the tool you build it with) helps you recognise it.
2. **📁 Where the code is.** On this computer (give the full folder path), in a public
   git repository (give its https address), or "I don't have the code". The folder
   must be inside one the person who set up the scanners allowed. Type its path, or
   click **📁 Browse…**. That opens the allowed folders: click a folder to open it,
   **⬆️ Up** to go back, and **✅ Use this folder** to fill in its path. It lists only
   folders a scan can read, so a few are hidden: dot-folders like `.git`, and
   `node_modules`. Your browser's own folder picker can't be used for this, because
   browsers never tell a web page where a folder is on your computer.
3. **🌐 Where it runs.** Only on your computer, on the internet, both, or not yet. Give
   the local address (your dev server's address, often on port 3000 or 5173) and/or the public
   https address. **On Linux, start your dev server on 0.0.0.0, not 127.0.0.1**, or
   the scanners can't reach it. For a public address you're asked whether you own the
   app or have written permission to test it. Scanning a site you don't own can be
   illegal, and unless you say **Yes**, scanners only run passive checks.

Click **💾 Save app**. The app's page opens.

### The app's page

Everything about one app is on one page, top to bottom.

**The summary.** What the app does, what it's built with, where its code is and where it
runs, then one **Overall** line across every check, for example "🟠 4 things to look at,
1 of them serious · last checked today". **✏️ Edit app info** opens the survey again;
**💾 Save** or **Cancel** brings you back. The next check uses whatever is saved then,
folder and addresses included. **🗑️ Delete app**, at the bottom of the edit view,
removes the app, its check settings and all its results.

**Checks on this app.** One row per check that's turned on, grouped into **Checks your
code** and **Checks your running app**, with what needs you first. Each row shows:

- what the check looks at (hover for the full summary);
- its **last result** in plain words: "✅ No problems found", "🔴 2 serious · 🟠 1 worth
  fixing", "⚠️ Couldn't finish" (hover for why), "⏭️ Skipped: your app wasn't running",
  or "⏳ Running 2 min · Downloading checks" with a progress bar when the check can tell;
- **when it runs** ("Weekly · Mon 09:00") and when it runs next. Times are in the
  installation's time zone, shown under the list;
- four buttons: **▶** run it now (up to 20 an hour), **🗓** change when it runs, **📄** see
  what happened, **⚙️** its settings, or turn it off.

**▶ Run all** starts every check that's ready. With more than six checks on, **Show**
filters the list to the ones that need attention, or the scheduled ones. The page
refreshes by itself while a check runs.

**More checks you can turn on** lists the checks that are off. **Turn on** asks whether
to run it now. A check that needs something the app doesn't have, such as its code or
an address, says what to add in ✏️ Edit app info. A new app starts with **✨ Turn on the
recommended checks**, which turns on every check that fits it, with sensible settings,
and starts them.

### What happened (📄)

**📄** opens the latest run of a check (choose an earlier one at the bottom, up to 20):

1. **What happened**: what the check did, what the result means for your app, and what
   to do next, in plain words. It ends with **Paste into your AI agent to fix**: one
   instruction, with a copy button, for the tool you build with (Claude Code, Cursor,
   Lovable and so on). It lists what was found and asks the agent to check each problem
   is real before fixing it, and to say what it changed. When there's nothing for an
   agent to do, it says so instead. Your AI model writes it the first time you open the run.
   That can take a minute or so, and a note says it's being written while you wait.
   It's saved with the run, so it opens straight away after that; **↻ Ask again**
   writes a fresh one. Only what's needed
   is sent: your app's language and framework, the check's description and results, and
   the end of its output, with your folder path and addresses replaced. Without an AI
   model you get a short summary instead, with a link to Config Manager.

   When the same check has finished before, What happened starts with what changed since
   then: how many problems are **new**, how many are **still there**, and how many are
   **no longer reported**. New ones come first, in the explanation and in the paste
   block. "No longer reported" doesn't always mean fixed: a problem also drops off when
   a file is moved or renamed, or a setting changed, and What happened says when the
   settings or the scanner's version changed between the two checks. The comparison is
   with the last check of the same kind that finished; failed runs are skipped. A
   problem counts as the same one when it has the same rule in the same file (the line
   number can change).
2. **What it found**, grouped into **Serious**, **Worth fixing** and **Minor**. Each opens
   to show **Where**, **What to do**, **💡 Explain this** (a plain explanation, and a
   prompt to paste into the tool you build with), and **Read more** when there is one.
   **🆕** marks something that wasn't there the last time (the same comparison What
   happened uses).
3. **Technical details**: each step and how long it took, the version, and the check's
   own output (secrets hidden). It opens by itself when a check failed, because the
   output usually says why.

A clean result means that check found nothing at the levels it reports. It never means
your app has no problems: What happened says what the check doesn't look at.

In the sidebar, each app shows its worst open problem (✅ when its last checks were
clean) and opens its page.

---

<a id="quick-reference"></a>

## 11. Quick reference

| Stage | Where | What you press | What you get |
|---|---|---|---|
| 1 | 🎤 Find your voice | write a Voice Prompt → **💾 Create Voice** | A reusable writing-style profile to pick per project |
| 2 | 📝 Business Survey, pages 1–4 | **Next ➡️** → **💾 Save Business Survey** | Your business, expertise and interests on file (one per account) |
| 2b | Bottom of survey page 4 | **✨ Generate Story Ideas** | 3–5 stories, each with an angle, a reason it lands, and three suggested post topics |
| — | A story panel | **🚀 Create Project** | A Campaign Project pre-filled from that story |
| 3 | 📁 Campaign Projects | **🎯 Complete Discovery & Generate Insights** | The project survey answered and saved |
| 3b | Project insights page | **🚀 Generate Strategic Campaigns** | **🎯 Project Post Ideas** — the actual posts in your series |
| 3c | Idea cards | tick **Generate Content** → pick a **🎤 Voice** → **🚀 Generate Content** | A draft on each selected card (25 per batch), in the chosen voice |
| 4 | An idea with a draft | **📝 Content Editor** | The full editor, with re-prompting and save |
| — | 🔥 Hot List | **☆ / ⭐**, **Open** | Your starred and most recent ideas, across projects |
