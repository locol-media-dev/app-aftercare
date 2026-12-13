"""The event catalogue: every point in core's lifecycle a plugin can subscribe to.

Each event has a name, a payload version, the delivery modes it allows, the sensitive
fields it may carry, and its payload schema as a pydantic model:

- sync  - core waits for the plugin's decision before the action completes (CORE-04).
- async - core records the event in a durable outbox and delivers it afterwards,
          at least once (CORE-05).

Sensitive fields (a password) are SecretStr in the payload model, so repr(), str()
and model_dump() print a mask, never the value. build_envelope() reveals one only
when the caller asks (`reveal_sensitive=True`, which only the sync hook runner does)
*and* the recipient opted in with `sensitive_fields` in plugins.yaml. Otherwise the
key is absent, not empty, so a plugin cannot mistake "not sent" for "blank".

Adding an event needs an entry here and an emit call at the lifecycle point. Nothing
in the registry, delivery client, hook runner or outbox changes.

Payloads carry ids, username and email: the minimum the first plugins need. An event
that carries user content must justify that in its own story. So far two do:
- ui.action.submitted (CORE-21), whose content is what the user typed into the
  declaring plugin's own form. It goes to that plugin alone (declarer_only).
- llm.generate (CORE-53), a *provider call*, not an event. Core asks an LLM-provider
  plugin to write text, so it carries the prompt, and that holds survey answers and
  drafts. That is the call's purpose. It goes only to the provider the user's chosen
  LLM belongs to, only synchronously, and is never stored in the outbox or logged.
- scan.requested (CORE-58), a *scanner call*. Core asks an app-scanner plugin to scan
  one of a user's apps, so it carries that app's target: the code folder or git URL
  and the app's addresses, built from the saved App survey. That is the call's
  purpose. It goes only to the plugin that owns the scanner, only synchronously.
Otherwise survey answers and drafts never travel. Every string here is untrusted data
for the plugin (CLAUDE.md §4.6).

Provider calls (`provider_call=True`) can't be subscribed to. They go to plugins that
declare `llm_provider` in plugins.yaml (plugins/llm_provider.py). Scanner calls
(`scanner_call=True`) go to plugins that declare `app_scanner` (plugins/app_scanner.py),
which also receive the app.* events automatically, each only for their own scanners.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field, SecretStr

SYNC = "sync"
ASYNC = "async"
MODES = (SYNC, ASYNC)


# ---- payloads (the `data` object of each envelope) ---------------------------

class RegistrationRequested(BaseModel):
    """Before an account is created. Plugins may reject it or place holds."""
    username: str
    email: str
    password: SecretStr


class HoldRef(BaseModel):
    name: str
    owner: str


class UserRegistered(BaseModel):
    """After an account is created (and committed), with any holds it was given."""
    user_id: str
    username: str
    email: str
    holds: list[HoldRef] = Field(default_factory=list)
    # hold name -> redemption URL. Each recipient sees only the links for holds it
    # owns (build_envelope), so one plugin never receives another's unlock link.
    redeem_links: dict[str, str] = Field(default_factory=dict)


class HoldLifted(BaseModel):
    """A hold was removed: by its plugin, by a redeemed link, or by an operator."""
    user_id: str
    username: str
    email: str
    hold: str
    lifted_by: Literal["plugin", "redemption", "operator"]
    remaining_holds: list[str] = Field(default_factory=list)


class HoldLinkReissued(BaseModel):
    """The account owner asked, from the login screen, for a fresh link for one hold.

    Core has already minted the link (and expired the previous one). The plugin that
    owns the hold, and only that plugin, receives it and sends it.
    """
    user_id: str
    username: str
    email: str
    hold: str
    redeem_links: dict[str, str] = Field(default_factory=dict)


class UserDeleted(BaseModel):
    """An account was deleted. Only the id: subscribers key their own data by it, and purge."""
    user_id: str
    deleted_by: str = Field(description="The plugin that requested it, or \"self\" when the "
                                        "account's owner deleted it (contract 2.2).")


class UiActionSubmitted(BaseModel):
    """A logged-in user submitted a plugin-declared UI action (CORE-20, CORE-21).

    The one event that carries what a user typed. That's justified because the input
    *is* the event: the plugin that declared the form can't do its job without it. It
    goes only to that plugin, is Fernet-encrypted in the outbox, and is bounded by the
    declaration (at most 5 fields of at most 4000 characters).
    """
    submission_id: str = Field(description="UUID, one per submission. Stable across retries: deduplicate on it.")
    action: str = Field(description="The ui_actions id the user submitted.")
    user_id: str
    username: str
    email: str
    screen: Optional[str] = Field(None, description="The Help topic key of the screen it was sent "
                                                    "from (e.g. business-survey-page-3), 'sidebar', or null.")
    values: dict[str, str] = Field(description="Field name -> what the user entered (a choice's option "
                                               "value). Verbatim and untrusted: render it inert.")


class LlmStatusRequested(BaseModel):
    """Provider call: can this provider write for this user right now, and with which models?"""
    user_id: str
    username: str


class LlmGenerateRequested(BaseModel):
    """Provider call: write text for this user.

    Carries the full prompt, including survey answers and drafts, because writing
    them is the point (see the module doc). Sync only, never stored or logged.
    """
    user_id: str
    username: str
    request_id: str = Field(description="UUID, one per generation. Not retried by core.")
    model: str = Field(description="One of the model ids the provider listed in its llm.status answer.")
    system: str = Field(description="The system prompt: role, output format, and the voice if one is chosen.")
    prompt: str = Field(description="The user prompt. Untrusted: it holds the user's own survey answers and drafts.")
    max_output_chars: int = Field(description="Core discards an answer whose text is longer than this.")


class ScannerCatalogueRequested(BaseModel):
    """Scanner call: which scanners does this plugin offer this user, and how are they set up?"""
    user_id: str


class ScannerFoldersRequested(BaseModel):
    """Scanner call: which folders may the owner pick for an app's code here? (CORE-70)

    Powers 📁 Browse… beside the App survey's folder path. Core can't see the owner's
    disk; the plugin that mounts their allowed folders can. Without `path` the plugin
    lists its allowed root folders; with one, the folders directly inside it.
    """
    user_id: str
    path: Optional[str] = Field(None, description="A folder path as the owner would type it (e.g. "
                                                  "C:\\Users\\you\\code). Absent: list the allowed roots.")


class CodeRef(BaseModel):
    kind: Literal["local_path", "git_url"] = Field(
        description="local_path: a folder on the owner's machine, as they typed it. git_url: an https repository.")
    value: str


class AppUrls(BaseModel):
    local: Optional[str] = Field(None, description="http(s) address on the owner's machine, e.g. http://localhost:3000.")
    public: Optional[str] = Field(None, description="https address on the internet.")


class ScanTarget(BaseModel):
    """What to scan, built from the app's saved App survey when the run is created (CORE-56).

    Never stored by core with the run: a changed folder or address applies to the next run.
    """
    code: Optional[CodeRef] = Field(None, description="Absent when the owner said they don't have the code.")
    urls: AppUrls = Field(default_factory=AppUrls)
    app_kind: Literal["web", "spa", "api", "unknown"] = "unknown"
    api_spec_url: Optional[str] = None
    owner_confirmed: bool = Field(False, description="The owner said they own the public address or may test it. "
                                                     "A statement, not proof. Active checks need it.")


class ScanRequested(BaseModel):
    """Scanner call: start a scan now (CORE-58). Answer within the timeout; report the
    outcome later through the plugin service API (/scans/{run_id}/status and /result)."""
    run_id: str = Field(description="UUID core issued for this run. Report against it.")
    user_id: str
    app_id: str
    scanner: str = Field(description="One of the scanner ids this plugin listed in scanner.catalogue.")
    trigger: Literal["manual"] = "manual"
    target: ScanTarget
    options: dict = Field(default_factory=dict, description="The owner's answers to the scanner's own questions.")


class ScanSchedule(BaseModel):
    kind: Literal["off", "daily", "weekly"]
    time: Optional[str] = Field(None, description="HH:MM, 24-hour, in the install's time zone. Absent when off.")
    day: Optional[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] = Field(
        None, description="weekly only.")


class AppScannerConfigured(BaseModel):
    """A user turned one of this plugin's scanners on for an app, or changed its schedule.

    Ids and the schedule only: never the answers, paths or addresses. Ask for a
    scheduled run when it's due (POST .../scans) and core returns the current target.
    """
    user_id: str
    app_id: str
    scanner: str
    schedule: ScanSchedule


class AppScannerRemoved(BaseModel):
    """A user turned one of this plugin's scanners off for an app. Drop its timer."""
    user_id: str
    app_id: str
    scanner: str


class AppDeleted(BaseModel):
    """A user deleted an app. Drop every timer and anything else kept for it."""
    user_id: str
    app_id: str


# ---- content events (contract 2.2, 04a §3 G3, API-GAP-27) -------------------
# What a user made, as ids only: a plugin that wants the text asks for it through the
# plugin service API, scoped by its token, or doesn't get it. Published after the user's
# own file has committed, on a separate shared-database transaction (plugins/outbox.py
# publish()), from the domain services, so the REST routes and MCP tools both emit them.

class ProfileSaved(BaseModel):
    """The business profile was saved (some answers changed)."""
    user_id: str
    version: int = Field(description="The profile's version after the save.")


class StoriesGenerated(BaseModel):
    """A new set of story ideas replaced the old one."""
    user_id: str
    set_id: str
    story_ids: list[str]


class ProjectCreated(BaseModel):
    """A campaign project was created."""
    user_id: str
    project_id: str
    question_set: str = Field(description="The question set's name, fixed at creation.")


class IdeasGenerated(BaseModel):
    """The AI broke a project into post ideas, replacing any it had."""
    user_id: str
    project_id: str
    idea_ids: list[str] = Field(description="In series order; the first introduces the series.")
    list_version: int


class DraftRef(BaseModel):
    idea_id: str
    version_id: str
    origin: str = Field(description="generated, revised, ... (the draft version's origin).")


class ContentGenerated(BaseModel):
    """The AI wrote drafts: a batch (one entry per idea drafted) or one revision."""
    user_id: str
    project_id: str
    versions: list[DraftRef]


class ContentSaved(BaseModel):
    """A draft written by hand (or by an assistant) became an idea's newest version."""
    user_id: str
    project_id: str
    idea_id: str
    version_id: str
    origin: str


CONTENT_EVENTS = ("profile.saved", "stories.generated", "project.created", "ideas.generated",
                  "content.generated", "content.saved")


# ---- catalogue --------------------------------------------------------------

@dataclass(frozen=True)
class EventSpec:
    name: str
    version: int
    modes: frozenset
    payload: type
    sensitive_fields: frozenset = field(default_factory=frozenset)
    # When set, the event is delivered only to the subscriber whose owns_holds contains
    # the payload's value for this field (e.g. "hold"), never to other subscribers.
    owner_only_field: Optional[str] = None
    # When True, the event is delivered only to one named plugin, the caller of
    # outbox.enqueue(..., recipient=), e.g. the plugin that declared a UI action.
    declarer_only: bool = False
    # A request core makes of an llm_provider plugin (CORE-53), not a lifecycle event.
    # It can't be subscribed to, and is sent only by plugins/llm_provider.py.
    provider_call: bool = False
    # A request core makes of an app_scanner plugin (CORE-57/58), not a lifecycle event.
    # It can't be subscribed to, and is sent only by plugins/app_scanner.py.
    scanner_call: bool = False


CATALOGUE: dict[str, EventSpec] = {
    spec.name: spec
    for spec in (
        EventSpec("user.registration.requested", 1, frozenset({SYNC}), RegistrationRequested,
                  frozenset({"password"})),
        EventSpec("user.registered", 1, frozenset({ASYNC}), UserRegistered),
        EventSpec("user.hold.lifted", 1, frozenset({ASYNC}), HoldLifted),
        EventSpec("user.hold.link_reissued", 1, frozenset({ASYNC}), HoldLinkReissued,
                  owner_only_field="hold"),
        EventSpec("user.deleted", 1, frozenset({ASYNC}), UserDeleted),
        EventSpec("ui.action.submitted", 1, frozenset({ASYNC}), UiActionSubmitted, declarer_only=True),
        EventSpec("llm.status", 1, frozenset({SYNC}), LlmStatusRequested, provider_call=True),
        EventSpec("llm.generate", 1, frozenset({SYNC}), LlmGenerateRequested, provider_call=True),
        EventSpec("scanner.catalogue", 1, frozenset({SYNC}), ScannerCatalogueRequested, scanner_call=True),
        EventSpec("scan.requested", 1, frozenset({SYNC}), ScanRequested, scanner_call=True),
        EventSpec("scanner.folders", 1, frozenset({SYNC}), ScannerFoldersRequested, scanner_call=True),
        # To the app_scanner plugin that owns the scanner, which subscribes implicitly
        # (registry.py). Never to anyone else.
        EventSpec("app.scanner.configured", 1, frozenset({ASYNC}), AppScannerConfigured, declarer_only=True),
        EventSpec("app.scanner.removed", 1, frozenset({ASYNC}), AppScannerRemoved, declarer_only=True),
        EventSpec("app.deleted", 1, frozenset({ASYNC}), AppDeleted, declarer_only=True),
        # Contract 2.2. Added last so the existing fixtures keep their delivery ids.
        EventSpec("profile.saved", 1, frozenset({ASYNC}), ProfileSaved),
        EventSpec("stories.generated", 1, frozenset({ASYNC}), StoriesGenerated),
        EventSpec("project.created", 1, frozenset({ASYNC}), ProjectCreated),
        EventSpec("ideas.generated", 1, frozenset({ASYNC}), IdeasGenerated),
        EventSpec("content.generated", 1, frozenset({ASYNC}), ContentGenerated),
        EventSpec("content.saved", 1, frozenset({ASYNC}), ContentSaved),
    )
}


# Delivered automatically to every plugin that declares app_scanner (registry.py).
APP_SCANNER_EVENTS = ("app.scanner.configured", "app.scanner.removed", "app.deleted")


# ---- envelope ---------------------------------------------------------------

def new_delivery_id() -> str:
    return str(uuid.uuid4())


def build_envelope(event: str, data: BaseModel, plugin, *, delivery_id: Optional[str] = None,
                   occurred_at: Optional[str] = None, reveal_sensitive: bool = False) -> dict:
    """The JSON-ready envelope `plugin` receives for this event.

        {"event", "version", "delivery_id", "occurred_at", "data"}

    `plugin` needs only `.sensitive_fields` and `.owns_holds` (a registry.Plugin).
    Per-recipient filtering happens here, so every delivery path gets it:
    - sensitive fields: present only if reveal_sensitive and the plugin opted in;
    - redeem_links: only the plugin's own holds.
    """
    spec = CATALOGUE[event]
    if not isinstance(data, spec.payload):
        raise TypeError(f"{event} expects {spec.payload.__name__}, got {type(data).__name__}")

    body = data.model_dump(mode="json", exclude=set(spec.sensitive_fields))
    if reveal_sensitive:
        for name in sorted(spec.sensitive_fields & set(plugin.sensitive_fields)):
            body[name] = getattr(data, name).get_secret_value()
    if "redeem_links" in body:
        body["redeem_links"] = {
            hold: url for hold, url in body["redeem_links"].items() if hold in plugin.owns_holds
        }

    return {
        "event": event,
        "version": spec.version,
        "delivery_id": delivery_id or new_delivery_id(),
        "occurred_at": occurred_at or datetime.now(timezone.utc).isoformat(),
        "data": body,
    }
