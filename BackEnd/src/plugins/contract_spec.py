"""Generates the published plugin contract in plugin-contract/ from the code.

The contract a plugin builds against (schemas, OpenAPI, signed fixtures) is derived
from the same pydantic models and functions core runs, never written by hand, so the
two cannot drift: tests/test_plugin_contract_spec.py regenerates everything and fails
if the checked-in files differ. To update them after a contract change:

    uv run --project BackEnd python scripts/generate_plugin_contract.py

and add a CHANGELOG.md entry (and bump PLUGIN_CONTRACT_VERSION) by hand.

Output is deterministic: fixed timestamps, fixed delivery ids, sorted keys. The
fixtures are signed with contract.TEST_ONLY_SIGNING_SECRET, which is public by design;
registry.py refuses to run a plugin configured with it.

Everything this module writes is published under Apache-2.0 (plugin-contract/LICENSE),
so plugin repositories, which may be proprietary, can vendor it. It must therefore
contain only the contract: message shapes, routes, sample bytes. Never core's code.
"""

import json
from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from plugins.contract import PLUGIN_CONTRACT_VERSION, TEST_ONLY_SIGNING_SECRET
from plugins import ui_actions
from plugins import app_scanner
from plugins.events import (
    CATALOGUE, AppDeleted, AppScannerConfigured, AppScannerRemoved, AppUrls, CodeRef, HoldLifted,
    HoldLinkReissued, HoldRef, LlmGenerateRequested, LlmStatusRequested, RegistrationRequested,
    ScannerCatalogueRequested, ScannerFoldersRequested, ScanRequested, ScanSchedule, ScanTarget, UiActionSubmitted, UserDeleted,
    UserRegistered, ProfileSaved, StoriesGenerated, ProjectCreated, IdeasGenerated, ContentGenerated,
    ContentSaved, DraftRef,
)
from plugins.hooks import MAX_HOLDS_PER_PLUGIN, MAX_MESSAGES_PER_PLUGIN, MAX_REDEEM_TTL_HOURS
from plugins.llm_provider import ERROR_CODES, MAX_MODELS, MAX_OUTPUT_CHARS, MODEL_LABEL_LIMIT
from plugins.registry import DEFAULT_LLM_TIMEOUT_SECONDS
from plugins.signing import sign

SERVICE_API_PREFIX = "/api/plugin/v1"
FIXTURE_TIME = int(datetime(2026, 10, 10, tzinfo=timezone.utc).timestamp())
FIXTURE_ISO = datetime.fromtimestamp(FIXTURE_TIME, timezone.utc).isoformat()


# ---- documentation-only models ----------------------------------------------
# hooks.py parses decisions leniently by hand (unknown keys ignored, bad entries
# dropped). These models are the published *shape*; test_plugin_contract_spec.py
# checks that every accepted fixture parses and every rejected one does not.

class Envelope(BaseModel):
    """Every delivery's body. `data` is the event's payload (schemas/events/)."""
    event: str
    version: int
    delivery_id: str = Field(description="UUID. Stable across retries of one delivery: deduplicate on it.")
    occurred_at: str = Field(description="ISO-8601, UTC.")
    data: dict


class DecisionHold(BaseModel):
    name: str = Field(description="Must be one of the plugin's owns_holds, or it is dropped.")
    message: str = Field("", description="Plain text shown to the account owner. One line, max 300 chars.")
    redeemable: bool = Field(False, description="true: core mints a single-use redeem link for this hold.")
    redeem_ttl_hours: int = Field(48, ge=1, le=MAX_REDEEM_TTL_HOURS)


class DecisionResponse(BaseModel):
    """A sync subscriber's answer (HTTP 2xx, JSON). Unknown keys are ignored."""
    decision: Literal["allow", "reject"]
    messages: list[str] = Field(default_factory=list, max_length=MAX_MESSAGES_PER_PLUGIN,
                                description="Plain text reasons, shown on reject.")
    holds: list[DecisionHold] = Field(default_factory=list, max_length=MAX_HOLDS_PER_PLUGIN,
                                      description="Only honoured with decision=allow.")


# The ui_actions block of a plugins.yaml entry (CORE-20). ui_actions.py parses it by
# hand. This is its published shape, so a plugin repo can validate its own snippet;
# test_plugin_contract_spec.py checks the published example passes both.

EXAMPLE_UI_ACTIONS = {"ui_actions": [{
    "id": "example_action",
    "label": "📝 Example",
    "title": "Tell us something",
    "note": "Sent with your username, email and the name of this screen.",
    "confirmation": "Thanks — a copy is on its way to {email}.",
    "fields": [
        {"name": "kind", "type": "choice", "label": "Type", "default": "a",
         "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]},
        {"name": "body", "type": "text", "label": "Message", "required": True,
         "min_length": 10, "max_length": 2000, "multiline": True},
    ],
}]}


class UiActionOption(BaseModel):
    value: str = Field(pattern=r"^[a-z0-9_]{1,32}$", description="Sent in values when chosen.")
    label: str = Field(max_length=ui_actions.OPTION_LABEL_LIMIT)


class UiActionField(BaseModel):
    """`choice` is a radio group (2-6 options); `text` is a box (multiline: a text area)."""
    name: str = Field(pattern=r"^[a-z0-9_]{1,32}$", description="The key in values.")
    type: Literal["choice", "text"]
    label: str = Field(max_length=ui_actions.FIELD_LABEL_LIMIT)
    required: bool = False
    default: Optional[str] = Field(None, description="choice: an option value (default: the first).")
    options: Optional[list[UiActionOption]] = Field(None, min_length=ui_actions.MIN_OPTIONS,
                                                    max_length=ui_actions.MAX_OPTIONS,
                                                    description="choice only.")
    min_length: Optional[int] = Field(None, ge=0, le=ui_actions.MAX_TEXT_LENGTH, description="text only.")
    max_length: Optional[int] = Field(None, ge=1, le=ui_actions.MAX_TEXT_LENGTH, description="text only.")
    multiline: Optional[bool] = Field(None, description="text only.")


class UiAction(BaseModel):
    """A button beside Help on every screen, and the dialog it opens. All copy is plain text,
    one line, shown verbatim. Submissions arrive as ui.action.submitted, to this plugin only."""
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    label: str = Field(max_length=ui_actions.LIMITS["label"], description="The button.")
    title: str = Field(max_length=ui_actions.LIMITS["title"], description="The dialog heading.")
    intro: Optional[str] = Field(None, max_length=ui_actions.LIMITS["intro"])
    note: Optional[str] = Field(None, max_length=ui_actions.LIMITS["note"], description="Small print.")
    confirmation: Optional[str] = Field(None, max_length=ui_actions.LIMITS["confirmation"],
                                        description="The toast after sending. {email} is the "
                                                    "user's account email; no other placeholder.")
    fields: list[UiActionField] = Field(min_length=1, max_length=ui_actions.MAX_FIELDS)


class UiActions(BaseModel):
    """plugins.yaml: `ui_actions` on a plugin entry. Needs an async subscription to ui.action.submitted."""
    model_config = {"json_schema_extra": {"examples": [EXAMPLE_UI_ACTIONS]}}

    ui_actions: list[UiAction] = Field(min_length=1, max_length=ui_actions.MAX_ACTIONS_PER_PLUGIN)


# LLM-provider plugins (CORE-53, contract 1.3). llm_provider.py parses answers leniently
# by hand. These are the published shapes.

class LlmProviderConfig(BaseModel):
    """plugins.yaml: `llm_provider` on a plugin entry. A provider-only plugin needs no subscriptions."""
    model_config = {"json_schema_extra": {"examples": [
        {"llm_provider": {"timeout_seconds": 170, "default_when_ready": True}}]}}

    timeout_seconds: float = Field(DEFAULT_LLM_TIMEOUT_SECONDS, gt=0,
                                   description="The llm.generate deadline. At most AFTERCARE_LLM_REQUEST_TIMEOUT "
                                               "less 10 seconds (170 by default).")
    default_when_ready: bool = Field(False, description="true: a user who hasn't chosen an LLM gets this "
                                                        "provider's first model while it answers ready and "
                                                        "accepts them. The first such provider wins.")


class LlmModel(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,64}$", description="Sent back as `model` in llm.generate.")
    label: str = Field(max_length=MODEL_LABEL_LIMIT, description="Shown in Config Manager. Plain text.")


class LlmStatusAnswer(BaseModel):
    """The answer to llm.status (HTTP 2xx, JSON). Unknown keys are ignored. Core caches it for 30 s."""
    ready: bool = Field(description="The provider can write right now (installed, signed in, ...).")
    accepts_user: bool = Field(description="The provider will write for this user. false: it's not offered to them.")
    models: list[LlmModel] = Field(default_factory=list, max_length=MAX_MODELS,
                                   description="What the user may choose. The first is the automatic default.")
    message: str = Field("", description="Plain text, one line, max 300 chars: what the person should do next "
                                         "when not ready. Shown in Config Manager.")


class LlmGenerateError(BaseModel):
    code: Literal[ERROR_CODES] = Field(description="not_ready, not_allowed and usage_limit show `message` to "
                                                   "the person; timeout and failed show core's own generic text.")
    message: str = Field("", description="Plain text, one line, max 300 chars.")


class LlmGenerateAnswer(BaseModel):
    """The answer to llm.generate (HTTP 2xx, JSON): `text`, or `error`. Never both."""
    text: Optional[str] = Field(None, max_length=MAX_OUTPUT_CHARS,
                                description="The generated text, in whatever format the system prompt asked for.")
    error: Optional[LlmGenerateError] = None


# App-scanner plugins (CORE-57, CORE-58, contract 1.4). app_scanner.py parses catalogue
# answers leniently by hand (bad scanners and questions are dropped). These are the
# published shapes.

class AppScannerConfig(BaseModel):
    """plugins.yaml: `app_scanner` on a plugin entry. Needs api_token_file. The plugin receives
    app.scanner.configured, app.scanner.removed and app.deleted automatically, for its own
    scanners only; they can't be subscribed to by hand."""
    model_config = {"extra": "forbid", "json_schema_extra": {"examples": [{"app_scanner": {}}]}}


class ScannerQuestionCondition(BaseModel):
    field: str = Field(description="The id of an earlier question of the same scanner.")
    value: str | list[str] = Field(description="Shown when that answer is this value (or one of these).")


class ScannerQuestion(BaseModel):
    """One of the scanner's own options, shown under its tick box. Core's question-set format."""
    id: str = Field(pattern=r"^[a-z0-9_]{1,40}$", description="The key in `options` on scan.requested.")
    type: Literal["text_input", "selectbox", "multiselect"] = "text_input"
    question: str = Field(max_length=app_scanner.LIMITS["question"])
    help: str = Field("", max_length=app_scanner.LIMITS["help"])
    options: list[str] = Field(default_factory=list, max_length=app_scanner.MAX_OPTIONS,
                               description="selectbox and multiselect only. Each at most 100 characters.")
    required: bool = False
    conditional_on: Optional[ScannerQuestionCondition] = None


class ScannerDefaults(BaseModel):
    options: dict = Field(default_factory=dict, description="Question id -> pre-filled answer.")
    run_now: bool = Field(False, description="Pre-tick 'Run now when I save'.")
    schedule: ScanSchedule = Field(default_factory=lambda: ScanSchedule(kind="off"))


class ScannerDescription(BaseModel):
    """One scanner, as a user is offered it. All text is plain text, shown escaped."""
    id: str = Field(pattern=r"^[a-z0-9-]{1,40}$", description="Unique in this plugin. Core's id is <plugin>/<id>.")
    name: str = Field(max_length=app_scanner.LIMITS["name"])
    category: str = Field("Other", max_length=app_scanner.LIMITS["category"], description="e.g. Security.")
    summary: str = Field("", max_length=app_scanner.LIMITS["summary"], description="One line beside the name.")
    explanation: str = Field("", max_length=app_scanner.LIMITS["explanation"],
                             description="What it checks, what it doesn't, how long it takes. Line breaks kept.")
    not_checked: str = Field("", max_length=app_scanner.LIMITS["not_checked"],
                             description="One line shown under a clean result, so nothing found isn't read as safe.")
    needs: list[Literal["code", "url"]] = Field(default_factory=list,
                                                description="code: a folder or git URL. url: a local or public address.")
    questions: list[ScannerQuestion] = Field(default_factory=list, max_length=app_scanner.MAX_QUESTIONS)
    defaults: ScannerDefaults = Field(default_factory=ScannerDefaults)
    ready: bool = Field(True, description="false: shown, but it can't run. Say why in message.")
    message: str = Field("", max_length=app_scanner.LIMITS["message"])


class ScannerCatalogueAnswer(BaseModel):
    """The answer to scanner.catalogue (HTTP 2xx, JSON). Core caches it for 5 minutes per user."""
    scanners: list[ScannerDescription] = Field(max_length=app_scanner.MAX_SCANNERS)


class ScanRequestedAnswer(BaseModel):
    """The answer to scan.requested (HTTP 2xx, JSON), within 3 seconds. Then report through the API."""
    accepted: bool
    code: Optional[Literal[app_scanner.REFUSAL_CODES]] = Field(None, description="When not accepted.")
    message: str = Field("", max_length=300, description="Plain text shown to the user when not accepted.")


class FolderEntry(BaseModel):
    name: str = Field(max_length=app_scanner.FOLDER_NAME_LIMIT, description="Shown on the button, e.g. my-app.")
    path: str = Field(max_length=app_scanner.FOLDER_PATH_LIMIT,
                      description="The full path as the owner would type it, e.g. C:\\Users\\you\\code\\my-app. "
                                  "Must pass the App survey's own check (absolute, no '..', no NUL).")

    @field_validator("path")
    @classmethod
    def _survey_would_accept(cls, value: str) -> str:
        from domains.app_health import apps  # the App survey's own rule, so a listed folder is always a savable answer
        problem = apps.bad_folder_path(value)
        if problem:
            raise ValueError(problem)
        return value


class ScannerFoldersAnswer(BaseModel):
    """The answer to scanner.folders (HTTP 2xx, JSON), within 3 seconds (contract 2.1, CORE-70).

    Without a `path` in the call: the allowed root folders. With one: the folders
    directly inside it, if it's inside an allowed root. Core drops entries whose path
    fails its check and keeps at most 500. A refusal is a `message` with no folders.
    Never list anything outside the allowed roots.
    """
    folders: list[FolderEntry] = Field(description="Folders only, never files.")
    parent: Optional[str] = Field(None, max_length=app_scanner.FOLDER_PATH_LIMIT,
                                  description="The folder one level up, while still inside an allowed root. "
                                              "Absent at a root: Web then goes back to the list of roots.")
    truncated: bool = Field(False, description="true when more folders exist than were listed.")
    message: str = Field("", max_length=app_scanner.LIMITS["message"],
                         description="Plain text shown above the list, e.g. why a path can't be browsed.")


# ---- schemas ----------------------------------------------------------------

def _dump(obj) -> str:
    return json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def _payload_schema(spec) -> dict:
    schema = spec.payload.model_json_schema()
    schema["title"] = f"{spec.name} v{spec.version} payload"
    for name in sorted(spec.sensitive_fields):
        # Present only for plugins that declare it in sensitive_fields, and only on
        # sync calls. Absent (not empty) otherwise, so not "required" in the schema.
        if name in schema.get("required", []):
            schema["required"].remove(name)
        schema["properties"][name]["description"] = (
            f"Sensitive. Sent only to plugins whose plugins.yaml entry lists {name!r} in "
            f"sensitive_fields, only on sync calls; absent otherwise. Never log or store it."
        )
    return schema


def _schemas() -> dict:
    files = {
        "schemas/envelope.schema.json": Envelope.model_json_schema(),
        "schemas/decision-response.schema.json": DecisionResponse.model_json_schema(),
        "schemas/plugins-yaml-ui-actions.schema.json": UiActions.model_json_schema(),
        "schemas/plugins-yaml-llm-provider.schema.json": LlmProviderConfig.model_json_schema(),
        "schemas/llm-status-answer.schema.json": LlmStatusAnswer.model_json_schema(),
        "schemas/llm-generate-answer.schema.json": LlmGenerateAnswer.model_json_schema(),
        "schemas/plugins-yaml-app-scanner.schema.json": AppScannerConfig.model_json_schema(),
        "schemas/scanner-catalogue-answer.schema.json": ScannerCatalogueAnswer.model_json_schema(),
        "schemas/scan-requested-answer.schema.json": ScanRequestedAnswer.model_json_schema(),
        "schemas/scanner-folders-answer.schema.json": ScannerFoldersAnswer.model_json_schema(),
    }
    for spec in CATALOGUE.values():
        files[f"schemas/events/{spec.name}.v{spec.version}.schema.json"] = _payload_schema(spec)
    return {path: _dump(schema) for path, schema in files.items()}


# ---- OpenAPI ----------------------------------------------------------------

def _refs(node, found: set) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            found.add(ref.rsplit("/", 1)[1])
        for value in node.values():
            _refs(value, found)
    elif isinstance(node, list):
        for value in node:
            _refs(value, found)


def _openapi(full: dict) -> str:
    paths = {p: ops for p, ops in full["paths"].items() if p.startswith(SERVICE_API_PREFIX)}
    all_schemas = full.get("components", {}).get("schemas", {})
    wanted, pending = set(), set()
    _refs(paths, pending)
    while pending:
        name = pending.pop()
        if name in wanted:
            continue
        wanted.add(name)
        _refs(all_schemas.get(name, {}), pending)
    return _dump({
        "openapi": full.get("openapi", "3.1.0"),
        "info": {
            "title": "App Aftercare plugin service API",
            "version": PLUGIN_CONTRACT_VERSION,
            "description": (
                "Plugins call core back with `Authorization: Bearer <api token>`. Every "
                "route is rate-limited per plugin (120/minute). Holds can only be acted "
                "on by the plugin that owns them (403 otherwise). The app-scanner routes "
                "are for plugins that declare app_scanner (403 otherwise), and only for "
                "runs core issued to the caller (404 otherwise)."
            ),
        },
        "paths": paths,
        "components": {
            "schemas": {name: all_schemas[name] for name in sorted(wanted) if name in all_schemas},
            "securitySchemes": {"pluginToken": {"type": "http", "scheme": "bearer"}},
        },
        "security": [{"pluginToken": []}],
    })


# ---- fixtures ---------------------------------------------------------------

def _delivery(description: str, event: str, data: dict, *, delivery_id: str,
              expect_signature_valid: bool = True, expect_contract_compatible: bool = True,
              tamper_signature: bool = False, timestamp: int = FIXTURE_TIME,
              contract_version: str = PLUGIN_CONTRACT_VERSION) -> str:
    envelope = {
        "event": event,
        "version": CATALOGUE[event].version,
        "delivery_id": delivery_id,
        "occurred_at": FIXTURE_ISO,
        "data": data,
    }
    body = json.dumps(envelope, separators=(",", ":"))
    signature = sign(TEST_ONLY_SIGNING_SECRET.encode(), timestamp, body.encode())
    if tamper_signature:
        signature = signature[:-4] + ("0000" if not signature.endswith("0000") else "1111")
    return _dump({
        "description": description,
        "signing_secret": TEST_ONLY_SIGNING_SECRET,
        "verify_at": FIXTURE_TIME + 30,
        "headers": {
            "Content-Type": "application/json",
            "X-Aftercare-Event": event,
            "X-Aftercare-Delivery": delivery_id,
            "X-Aftercare-Timestamp": str(timestamp),
            "X-Aftercare-Signature": signature,
            "X-Aftercare-Contract-Version": contract_version,
        },
        "body": body,
        "expect": {
            "signature_valid": expect_signature_valid,
            "contract_compatible": expect_contract_compatible,
        },
    })


def _fixture_payloads() -> dict:
    """One example payload per event, as a recipient would receive it."""
    requested = RegistrationRequested(username="example-user", email="user@example.com",
                                      password="correct horse battery staple")
    registered = UserRegistered(
        user_id="0192f000-0000-7000-8000-000000000001", username="example-user",
        email="user@example.com", holds=[HoldRef(name="example_hold", owner="example-plugin")],
        redeem_links={"example_hold": "https://app.example.com/?redeem=EXAMPLE-TOKEN-NOT-REAL"},
    )
    lifted = HoldLifted(
        user_id="0192f000-0000-7000-8000-000000000001", username="example-user",
        email="user@example.com", hold="example_hold", lifted_by="redemption", remaining_holds=[],
    )
    reissued = HoldLinkReissued(
        user_id="0192f000-0000-7000-8000-000000000001", username="example-user",
        email="user@example.com", hold="example_hold",
        redeem_links={"example_hold": "https://app.example.com/?redeem=EXAMPLE-TOKEN-NOT-REAL-2"},
    )
    requested_data = requested.model_dump(mode="json")
    requested_data["password"] = requested.password.get_secret_value()
    return {
        "user.registration.requested": requested_data,
        "user.registered": registered.model_dump(mode="json"),
        "user.hold.lifted": lifted.model_dump(mode="json"),
        "user.hold.link_reissued": reissued.model_dump(mode="json"),
        "user.deleted": UserDeleted(user_id="0192f000-0000-7000-8000-000000000001",
                                    deleted_by="example-plugin").model_dump(mode="json"),
        "ui.action.submitted": UiActionSubmitted(
            submission_id="0192f000-0000-7000-8000-0000000000aa", action="example_action",
            user_id="0192f000-0000-7000-8000-000000000001", username="example-user",
            email="user@example.com", screen="business-survey-page-3",
            values={"kind": "a", "body": "An example message, exactly as typed."},
        ).model_dump(mode="json"),
        "llm.status": LlmStatusRequested(user_id="0192f000-0000-7000-8000-000000000001",
                                         username="example-user").model_dump(mode="json"),
        "llm.generate": LlmGenerateRequested(
            user_id="0192f000-0000-7000-8000-000000000001", username="example-user",
            request_id="0192f000-0000-7000-8000-0000000000bb", model="example-model",
            system="You are a professional digital marketing expert. Generate output in HTML.",
            prompt="Business Survey: {...}\n\nWrite a post introducing the series.",
            max_output_chars=MAX_OUTPUT_CHARS,
        ).model_dump(mode="json"),
        "scanner.catalogue": ScannerCatalogueRequested(
            user_id="0192f000-0000-7000-8000-000000000001").model_dump(mode="json"),
        "scan.requested": ScanRequested(
            run_id="0192f000-0000-7000-8000-0000000000cc", user_id="0192f000-0000-7000-8000-000000000001",
            app_id="0192f000-0000-7000-8000-0000000000dd", scanner="example-scanner",
            target=ScanTarget(code=CodeRef(kind="local_path", value="/home/you/code/my-app"),
                              urls=AppUrls(local="http://localhost:3000", public="https://my-app.example.com"),
                              app_kind="spa", owner_confirmed=True),
            options={"depth": "Quick"},
        ).model_dump(mode="json"),
        "scanner.folders": ScannerFoldersRequested(
            user_id="0192f000-0000-7000-8000-000000000001", path="/home/you/code").model_dump(mode="json"),
        "app.scanner.configured": AppScannerConfigured(
            user_id="0192f000-0000-7000-8000-000000000001", app_id="0192f000-0000-7000-8000-0000000000dd",
            scanner="example-scanner", schedule=ScanSchedule(kind="weekly", time="09:00", day="mon"),
        ).model_dump(mode="json"),
        "app.scanner.removed": AppScannerRemoved(
            user_id="0192f000-0000-7000-8000-000000000001", app_id="0192f000-0000-7000-8000-0000000000dd",
            scanner="example-scanner").model_dump(mode="json"),
        "app.deleted": AppDeleted(user_id="0192f000-0000-7000-8000-000000000001",
                                  app_id="0192f000-0000-7000-8000-0000000000dd").model_dump(mode="json"),
        "profile.saved": ProfileSaved(user_id="0192f000-0000-7000-8000-000000000001",
                                      version=3).model_dump(mode="json"),
        "stories.generated": StoriesGenerated(
            user_id="0192f000-0000-7000-8000-000000000001", set_id="0192f000-0000-7000-8000-0000000000e0",
            story_ids=["0192f000-0000-7000-8000-0000000000e1", "0192f000-0000-7000-8000-0000000000e2"],
        ).model_dump(mode="json"),
        "project.created": ProjectCreated(
            user_id="0192f000-0000-7000-8000-000000000001", project_id="0192f000-0000-7000-8000-0000000000f0",
            question_set="Tell your story").model_dump(mode="json"),
        "ideas.generated": IdeasGenerated(
            user_id="0192f000-0000-7000-8000-000000000001", project_id="0192f000-0000-7000-8000-0000000000f0",
            idea_ids=["0192f000-0000-7000-8000-0000000000f1", "0192f000-0000-7000-8000-0000000000f2"],
            list_version=1).model_dump(mode="json"),
        "content.generated": ContentGenerated(
            user_id="0192f000-0000-7000-8000-000000000001", project_id="0192f000-0000-7000-8000-0000000000f0",
            versions=[DraftRef(idea_id="0192f000-0000-7000-8000-0000000000f1",
                               version_id="0192f000-0000-7000-8000-0000000000f3", origin="generated")],
        ).model_dump(mode="json"),
        "content.saved": ContentSaved(
            user_id="0192f000-0000-7000-8000-000000000001", project_id="0192f000-0000-7000-8000-0000000000f0",
            idea_id="0192f000-0000-7000-8000-0000000000f1", version_id="0192f000-0000-7000-8000-0000000000f4",
            origin="manual").model_dump(mode="json"),
    }


def _fixtures() -> dict:
    files = {}
    payloads = _fixture_payloads()
    for index, event in enumerate(CATALOGUE, start=1):
        delivery_id = f"00000000-0000-4000-8000-{index:012d}"
        files[f"fixtures/deliveries/{event}.valid.json"] = _delivery(
            f"A valid {event} delivery"
            + (" to a plugin that opted in to the password" if CATALOGUE[event].sensitive_fields else ""),
            event, payloads[event], delivery_id=delivery_id)

    event, data = "user.registered", payloads["user.registered"]
    files["fixtures/deliveries/bad-signature.json"] = _delivery(
        "Signature does not match the body: reject with 401.",
        event, data, delivery_id="00000000-0000-4000-8000-000000000101",
        expect_signature_valid=False, tamper_signature=True)
    files["fixtures/deliveries/stale-timestamp.json"] = _delivery(
        "Correctly signed, but the timestamp is 10 minutes before verify_at: reject as a replay.",
        event, data, delivery_id="00000000-0000-4000-8000-000000000102",
        expect_signature_valid=False, timestamp=FIXTURE_TIME + 30 - 600)
    files["fixtures/deliveries/wrong-contract-version.json"] = _delivery(
        "Correctly signed, but from a core whose contract major version this plugin does "
        "not support: the signature verifies, the version check should fail.",
        event, data, delivery_id="00000000-0000-4000-8000-000000000103",
        expect_contract_compatible=False, contract_version="3.0.0")

    accepted = {
        "allow": {"decision": "allow"},
        "reject-with-messages": {"decision": "reject",
                                 "messages": ["Password must be at least 12 characters"]},
        "allow-with-hold": {"decision": "allow", "holds": [
            {"name": "example_hold", "message": "Check your inbox to verify your email."}]},
        "allow-with-redeemable-hold": {"decision": "allow", "holds": [
            {"name": "example_hold", "message": "Check your inbox to verify your email.",
             "redeemable": True, "redeem_ttl_hours": 48}]},
        "unknown-keys-ignored": {"decision": "allow", "score": 0.93, "debug": {"x": 1}},
    }
    rejected = {
        "missing-decision": {"messages": ["no decision key"]},
        "unknown-decision": {"decision": "maybe"},
        "not-an-object": ["allow"],
        "decision-wrong-type": {"decision": True},
    }
    for name, body in accepted.items():
        files[f"fixtures/decisions/accepted/{name}.json"] = _dump(body)
    for name, body in rejected.items():
        files[f"fixtures/decisions/rejected/{name}.json"] = _dump(body)

    llm_accepted = {
        "status-ready": {"ready": True, "accepts_user": True,
                         "models": [{"id": "example-model", "label": "Example model"}]},
        "status-not-ready": {"ready": False, "accepts_user": True, "models": [],
                             "message": "Sign in to the provider, then reload this page."},
        "status-not-for-this-user": {"ready": True, "accepts_user": False, "models": []},
        "generate-text": {"text": "<p>Here is the post.</p>"},
        "generate-error-usage-limit": {"error": {"code": "usage_limit",
                                                 "message": "The usage limit resets at 18:00."}},
    }
    llm_rejected = {
        "status-missing-ready": {"accepts_user": True, "models": []},
        "status-not-an-object": ["ready"],
        "generate-empty-text": {"text": "   "},
        "generate-unknown-error-code": {"error": {"code": "maybe"}},
    }
    for name, body in llm_accepted.items():
        files[f"fixtures/llm/accepted/{name}.json"] = _dump(body)
    for name, body in llm_rejected.items():
        files[f"fixtures/llm/rejected/{name}.json"] = _dump(body)

    example_scanner = {
        "id": "example-scanner", "name": "Example scanner", "category": "Security",
        "summary": "Checks one thing about your app.",
        "explanation": "What it checks.\n\nWhat it doesn't check, and how long it takes.",
        "not_checked": "It doesn't look at anything else.",
        "needs": ["url"],
        "questions": [
            {"id": "depth", "type": "selectbox", "question": "How deep?", "options": ["Quick", "Thorough"]},
            {"id": "extra", "type": "text_input", "question": "Anything else?",
             "conditional_on": {"field": "depth", "value": "Thorough"}},
        ],
        "defaults": {"options": {"depth": "Quick"}, "run_now": True,
                     "schedule": {"kind": "weekly", "time": "09:00", "day": "mon"}},
        "ready": True,
    }
    scanner_accepted = {
        "catalogue-one-scanner": {"scanners": [example_scanner]},
        "catalogue-not-ready": {"scanners": [{**example_scanner, "ready": False,
                                              "message": "Start the scanner's helper container first."}]},
        "catalogue-empty": {"scanners": []},
        "scan-accepted": {"accepted": True},
        "scan-refused-busy": {"accepted": False, "code": "busy",
                              "message": "The scanner queue is full. Try again in a few minutes."},
        "folders-roots": {"folders": [{"name": "/home/you/code", "path": "/home/you/code"},
                                      {"name": "C:\\Users\\you\\code", "path": "C:\\Users\\you\\code"}]},
        "folders-inside": {"folders": [{"name": "my-app", "path": "/home/you/code/my-app"}],
                           "parent": None, "truncated": False},
        "folders-empty": {"folders": [], "parent": "/home/you/code"},
        "folders-refused": {"folders": [], "message": "That folder isn't inside the allowed folders."},
    }
    scanner_rejected = {
        "catalogue-missing-scanners": {"items": []},
        "catalogue-bad-scanner-id": {"scanners": [{**example_scanner, "id": "Not Valid"}]},
        "scan-missing-accepted": {"code": "busy"},
        "scan-unknown-code": {"accepted": False, "code": "maybe"},
        "folders-missing-folders": {"ok": True},
        "folders-relative-path": {"folders": [{"name": "my-app", "path": "code/my-app"}]},
        "folders-dot-dot": {"folders": [{"name": "up", "path": "/home/you/code/../secret"}]},
    }
    for name, body in scanner_accepted.items():
        files[f"fixtures/scanner/accepted/{name}.json"] = _dump(body)
    for name, body in scanner_rejected.items():
        files[f"fixtures/scanner/rejected/{name}.json"] = _dump(body)
    return files


def build_files(openapi: dict) -> dict:
    """Every generated file under plugin-contract/, as {relative path: text}.

    `openapi` is core's full OpenAPI document (main.app.openapi()); only the plugin
    service API's routes are published.
    """
    return {
        "VERSION": PLUGIN_CONTRACT_VERSION + "\n",
        **_schemas(),
        "openapi.json": _openapi(openapi),
        **_fixtures(),
    }
