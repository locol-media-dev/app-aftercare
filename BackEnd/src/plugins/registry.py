"""Which plugins exist, where they live, what they receive. Loaded from plugins.yaml.

The operator declares plugins in one file, `plugins.yaml` in
AFTERCARE_PLUGINS_CONFIG_LOCATION (a ConfigMap in k8s), with each plugin's secrets in
separate files under AFTERCARE_PLUGINS_SECRETS_LOCATION (a Secret volume). There is no
UI and no per-user configuration: keeping URLs in operator hands is what keeps SSRF
down to misconfiguration (egress.py). The file is read once, at startup or on first
use. Changing it needs a rollout, like every other ConfigMap value.

    plugins:
      - name: example-plugin                     # ^[a-z0-9-]+$, unique
        url: http://example-plugin:8080/hook     # checked by egress.py
        contract: "^2.0"                         # plugin-contract range it was built for
        signing_secret_file: example-plugin.signing   # outbound HMAC secret
        api_token_file: example-plugin.token          # optional: inbound service API token
        owns_holds: [example_hold]               # holds it may place and lift
        sensitive_fields: [password]             # default none; sync-only plugins only
        subscriptions:
          - { event: user.registration.requested, mode: sync, timeout_seconds: 2, on_failure: deny }
        ui_actions: [...]                        # optional: buttons beside Help (ui_actions.py)
        llm_provider:                            # optional: the plugin writes text (CORE-53)
          timeout_seconds: 170                   #   generation deadline (llm_timeout_ceiling())
          default_when_ready: true               #   may become users' default LLM when ready
        app_scanner: {}                          # optional: the plugin scans users' apps (CORE-57)

A plugin needs subscriptions, llm_provider, app_scanner, or a mix. A provider-only
plugin has no subscriptions: core calls it (llm.status, llm.generate); it doesn't listen
to events. An app_scanner plugin is called (scanner.catalogue, scan.requested), needs an
api_token_file to report results, and receives app.scanner.configured,
app.scanner.removed and app.deleted automatically: they can't be subscribed to by hand.

A config with *any* problem does not crash BackEnd. Each problem is logged as one
[ERROR] line, login keeps working, and registration answers "temporarily
unavailable" (registration_blocked()). Skipping a plugin the operator expected to
run, say the one that enforces password strength, would silently admit sign-ups that
policy should have stopped, so the failure is closed, not open. The one exception is
ui_actions: a bad one is dropped and logged, and blocks nothing (ui_actions.py).

Nothing here runs when plugins are disabled: no file is opened, and every lookup
returns empty. That is the Compose/personal default.
"""

import hmac
import os
import re
import threading
from dataclasses import dataclass, field
from typing import NamedTuple, Optional

import yaml

import plugins
from plugins import contract, ui_actions
from plugins.egress import EgressError, EgressSettings, check_url
from plugins.events import APP_SCANNER_EVENTS, ASYNC, CATALOGUE, MODES, SYNC
from plugins.redemption import web_url_problem
from safe_paths import resolve_within

CONFIG_FILENAME = "plugins.yaml"
DEFAULT_TIMEOUT_SECONDS = 3
MAX_TIMEOUT_SECONDS = 10
MIN_SECRET_LENGTH = 32

_NAME = re.compile(r"^[a-z0-9-]{1,63}$")
_HOLD = re.compile(r"^[a-z0-9_]{1,64}$")
_PLUGIN_KEYS = {"name", "url", "contract", "signing_secret_file", "api_token_file",
                "owns_holds", "sensitive_fields", "subscriptions", "may_delete_held_accounts",
                "ui_actions", "llm_provider", "app_scanner"}
_SUBSCRIPTION_KEYS = {"event", "mode", "timeout_seconds", "on_failure"}
_LLM_PROVIDER_KEYS = {"timeout_seconds", "default_when_ready"}
_ON_FAILURE = ("allow", "deny")
DEFAULT_LLM_TIMEOUT_SECONDS = 120
# How long core waits for an app_scanner plugin's async app.* deliveries.
APP_SCANNER_EVENT_TIMEOUT_SECONDS = 5


def llm_timeout_ceiling() -> int:
    """The longest an llm.generate call may take: AFTERCARE_LLM_REQUEST_TIMEOUT less 10 s.

    Web gives up on a generation request after AFTERCARE_LLM_REQUEST_TIMEOUT (default 180).
    The provider must give up first, so the person sees the provider's own error rather
    than Web's timeout. BackEnd and Web share one container in every deployment, so
    both read the same value.
    """
    try:
        request_timeout = int(os.environ.get("AFTERCARE_LLM_REQUEST_TIMEOUT", "180"))
    except ValueError:
        request_timeout = 180
    return max(10, request_timeout - 10)


class Secret:
    """Bytes that never appear in repr, str or logs. Call reveal() at the point of use."""

    __slots__ = ("_value",)

    def __init__(self, value: bytes):
        self._value = value

    def reveal(self) -> bytes:
        return self._value

    def __repr__(self) -> str:
        return "Secret('**********')"

    __str__ = __repr__


@dataclass(frozen=True)
class Subscription:
    event: str
    mode: str
    timeout_seconds: float
    on_failure: Optional[str]  # sync only: "allow" or "deny"


@dataclass(frozen=True)
class LlmProvider:
    """The llm_provider block of a plugin entry (CORE-53)."""
    timeout_seconds: float
    # Operator opt-in: when the provider says it is ready and accepts a user, that user
    # gets it as their default LLM unless they chose one themselves.
    default_when_ready: bool = False


@dataclass(frozen=True)
class AppScanner:
    """The app_scanner block of a plugin entry (CORE-57). No keys in contract 1.4."""


@dataclass(frozen=True)
class Plugin:
    name: str
    url: str
    contract: str
    signing_secret: Secret = field(repr=False)
    api_token: Optional[Secret] = field(repr=False, default=None)
    subscriptions: tuple = ()
    owns_holds: frozenset = frozenset()
    sensitive_fields: frozenset = frozenset()
    # May delete accounts that hold one of its holds and never got in (CORE-15).
    may_delete_held_accounts: bool = False
    # Buttons beside Help that this plugin declared (CORE-20), valid ones only.
    ui_actions: tuple = ()
    # Set when the plugin writes text for users (CORE-53).
    llm_provider: Optional[LlmProvider] = None
    # Set when the plugin offers scanners for users' apps (CORE-57).
    app_scanner: Optional[AppScanner] = None


class Subscriber(NamedTuple):
    plugin: Plugin
    subscription: Subscription


@dataclass(frozen=True)
class RegistryState:
    plugins: tuple = ()
    errors: tuple = ()
    warnings: tuple = ()
    # Problems with ui_actions. Logged as errors, but they don't block registration:
    # the action is dropped and everything else works.
    ui_action_errors: tuple = ()


_EMPTY = RegistryState()
_state: Optional[RegistryState] = None
_lock = threading.Lock()


# ---- loading ----------------------------------------------------------------

def _config_dir() -> str:
    return os.environ.get("AFTERCARE_PLUGINS_CONFIG_LOCATION", "./config/plugins")


def _secrets_dir() -> str:
    return os.environ.get("AFTERCARE_PLUGINS_SECRETS_LOCATION", "../keys/plugins")


def _read_secret(filename, label: str, what: str, errors: list) -> Optional[Secret]:
    """Read one secret file. Problems go to `errors`; the value never does."""
    if not isinstance(filename, str) or not filename.strip():
        errors.append(f"{label}: {what} must be a file name")
        return None
    try:
        path = resolve_within(_secrets_dir(), filename)
    except ValueError:
        errors.append(f"{label}: {what} {filename!r} is outside AFTERCARE_PLUGINS_SECRETS_LOCATION")
        return None
    try:
        with open(path, "rb") as f:
            value = f.read().strip()
    except OSError:
        errors.append(f"{label}: {what} {filename!r} is missing or unreadable")
        return None
    if value == contract.TEST_ONLY_SIGNING_SECRET.encode():
        errors.append(f"{label}: {what} {filename!r} holds the published test-only secret")
        return None
    if len(value) < MIN_SECRET_LENGTH:
        errors.append(f"{label}: {what} {filename!r} is shorter than {MIN_SECRET_LENGTH} characters")
        return None
    return Secret(value)


def _string_list(value, label: str, key: str, pattern: re.Pattern, errors: list) -> frozenset:
    if value is None:
        return frozenset()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        errors.append(f"{label}: {key} must be a list of names")
        return frozenset()
    bad = [v for v in value if not pattern.match(v)]
    if bad:
        errors.append(f"{label}: {key} has invalid names {bad}")
    return frozenset(v for v in value if pattern.match(v))


def _parse_llm_provider(raw, label: str, errors: list) -> Optional[LlmProvider]:
    if raw is None:
        return None
    where = f"{label}: llm_provider"
    if not isinstance(raw, dict):
        errors.append(f"{where} must be a mapping")
        return None
    unknown = set(raw) - _LLM_PROVIDER_KEYS
    if unknown:
        errors.append(f"{where} has unknown keys {sorted(unknown)}")
        return None
    ceiling = llm_timeout_ceiling()
    timeout = raw.get("timeout_seconds", min(DEFAULT_LLM_TIMEOUT_SECONDS, ceiling))
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= ceiling:
        errors.append(f"{where}: timeout_seconds must be a number above 0 and at most {ceiling} "
                      f"(AFTERCARE_LLM_REQUEST_TIMEOUT less 10)")
        return None
    default_when_ready = raw.get("default_when_ready", False)
    if not isinstance(default_when_ready, bool):
        errors.append(f"{where}: default_when_ready must be true or false")
        return None
    return LlmProvider(float(timeout), default_when_ready)


def _parse_app_scanner(raw, label: str, errors: list) -> Optional[AppScanner]:
    if raw is None:
        return None
    where = f"{label}: app_scanner"
    if not isinstance(raw, dict):
        errors.append(f"{where} must be a mapping ({{}} for now)")
        return None
    if raw:
        errors.append(f"{where} has unknown keys {sorted(raw)}")
        return None
    return AppScanner()


def _parse_subscriptions(raw, label: str, errors: list, optional: bool = False) -> tuple:
    if optional and (raw is None or raw == []):
        return ()
    if not isinstance(raw, list) or not raw:
        errors.append(f"{label}: subscriptions must be a non-empty list")
        return ()
    subscriptions, seen = [], set()
    for index, entry in enumerate(raw):
        where = f"{label}: subscriptions[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{where} must be a mapping")
            continue
        unknown = set(entry) - _SUBSCRIPTION_KEYS
        if unknown:
            errors.append(f"{where} has unknown keys {sorted(unknown)}")
        event, mode = entry.get("event"), entry.get("mode")
        spec = CATALOGUE.get(event)
        if spec is None:
            errors.append(f"{where}: unknown event {event!r}")
            continue
        if spec.provider_call:
            errors.append(f"{where}: {event} is a call core makes to an llm_provider plugin; "
                          f"declare llm_provider instead of subscribing to it")
            continue
        if spec.scanner_call or event in APP_SCANNER_EVENTS:
            errors.append(f"{where}: {event} goes to app_scanner plugins automatically; "
                          f"declare app_scanner instead of subscribing to it")
            continue
        if mode not in MODES:
            errors.append(f"{where}: mode must be one of {list(MODES)}")
            continue
        if mode not in spec.modes:
            errors.append(f"{where}: {event} cannot be delivered {mode} (allowed: {sorted(spec.modes)})")
            continue
        if event in seen:
            errors.append(f"{where}: {event} is subscribed more than once")
            continue
        seen.add(event)

        timeout = entry.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
                or not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            errors.append(f"{where}: timeout_seconds must be a number above 0 and at most {MAX_TIMEOUT_SECONDS}")
            continue

        on_failure = entry.get("on_failure")
        if mode == ASYNC and on_failure is not None:
            errors.append(f"{where}: on_failure applies to sync subscriptions only")
            continue
        if mode == SYNC:
            # deny is the default: a policy hook that cannot be reached should stop
            # the action, and allow has to be chosen deliberately.
            on_failure = on_failure or "deny"
            if on_failure not in _ON_FAILURE:
                errors.append(f"{where}: on_failure must be 'allow' or 'deny'")
                continue
        subscriptions.append(Subscription(event, mode, float(timeout), on_failure))
    return tuple(subscriptions)


def _parse_plugin(raw, index: int, settings: EgressSettings, errors: list, warnings: list,
                  ui_errors: list) -> Optional[Plugin]:
    if not isinstance(raw, dict):
        errors.append(f"plugins[{index}] must be a mapping")
        return None
    name = raw.get("name")
    label = f"plugin {name!r}" if isinstance(name, str) else f"plugins[{index}]"
    before = len(errors)

    unknown = set(raw) - _PLUGIN_KEYS
    if unknown:
        errors.append(f"{label}: unknown keys {sorted(unknown)}")
    if not isinstance(name, str) or not _NAME.match(name):
        errors.append(f"{label}: name must match ^[a-z0-9-]+$ (max 63 characters)")

    url = raw.get("url")
    if not isinstance(url, str) or not url.strip():
        errors.append(f"{label}: url is required")
    else:
        try:
            warnings += [f"{label}: {w}" for w in check_url(url.strip(), settings)]
        except EgressError as e:
            errors.append(f"{label}: url rejected: {e}")

    range_spec = raw.get("contract")
    if not isinstance(range_spec, str):
        errors.append(f"{label}: contract (a semver range such as \"^1.0\") is required")
    else:
        try:
            if not contract.satisfies(contract.PLUGIN_CONTRACT_VERSION, range_spec):
                errors.append(f"{label}: contract {range_spec!r} does not accept this core's "
                              f"plugin contract {contract.PLUGIN_CONTRACT_VERSION}")
        except ValueError as e:
            errors.append(f"{label}: contract {range_spec!r} is not a valid range ({e})")

    signing_secret = _read_secret(raw.get("signing_secret_file"), label, "signing_secret_file", errors)
    api_token = None
    if raw.get("api_token_file") is not None:
        api_token = _read_secret(raw.get("api_token_file"), label, "api_token_file", errors)

    owns_holds = _string_list(raw.get("owns_holds"), label, "owns_holds", _HOLD, errors)
    sensitive = _string_list(raw.get("sensitive_fields"), label, "sensitive_fields", _HOLD, errors)
    llm_provider = _parse_llm_provider(raw.get("llm_provider"), label, errors)
    app_scanner = _parse_app_scanner(raw.get("app_scanner"), label, errors)
    # A provider-only or scanner-only plugin listens to no events of its own choosing,
    # so subscriptions may be left out.
    subscriptions = _parse_subscriptions(
        raw.get("subscriptions"), label, errors,
        optional=raw.get("llm_provider") is not None or raw.get("app_scanner") is not None)
    if app_scanner is not None:
        if not raw.get("api_token_file"):
            errors.append(f"{label}: app_scanner needs an api_token_file: scanners report "
                          f"their results through the plugin service API")
        # The app.* events, to this plugin only (declarer_only), for its own scanners.
        subscriptions = subscriptions + tuple(
            Subscription(event, ASYNC, float(APP_SCANNER_EVENT_TIMEOUT_SECONDS), None)
            for event in APP_SCANNER_EVENTS)

    if sensitive:
        # Sensitive fields travel only on sync calls, which are never stored. A plugin
        # that receives them is kept to sync subscriptions, so nothing it is sent can
        # sit in the outbox or be retried later.
        if any(s.mode == ASYNC for s in subscriptions):
            errors.append(f"{label}: sensitive_fields is only allowed on a plugin with no async subscriptions")
        carried = set().union(*(CATALOGUE[s.event].sensitive_fields for s in subscriptions)) if subscriptions else set()
        extra = sorted(sensitive - carried)
        if extra:
            errors.append(f"{label}: sensitive_fields {extra} are not carried by any event it subscribes to")

    may_delete = raw.get("may_delete_held_accounts", False)
    if not isinstance(may_delete, bool):
        errors.append(f"{label}: may_delete_held_accounts must be true or false")
    elif may_delete and not owns_holds:
        errors.append(f"{label}: may_delete_held_accounts needs owns_holds: it only covers "
                      f"accounts holding the plugin's own holds")
    elif may_delete and not raw.get("api_token_file"):
        errors.append(f"{label}: may_delete_held_accounts needs an api_token_file to call the service API")

    owner_only = sorted(s.event for s in subscriptions if CATALOGUE[s.event].owner_only_field)
    if owner_only and not owns_holds:
        errors.append(f"{label}: {owner_only} are delivered only to a hold's owner, so the plugin "
                      f"must list the holds it owns in owns_holds")

    if len(errors) > before:
        return None
    actions = ui_actions.parse(raw.get("ui_actions"), name, subscriptions, ui_errors)
    return Plugin(
        name=name, url=url.strip(), contract=range_spec, signing_secret=signing_secret,
        api_token=api_token, subscriptions=subscriptions, owns_holds=owns_holds,
        sensitive_fields=sensitive, may_delete_held_accounts=may_delete is True,
        ui_actions=actions, llm_provider=llm_provider, app_scanner=app_scanner,
    )


def _read_config(errors: list) -> Optional[list]:
    try:
        path = resolve_within(_config_dir(), CONFIG_FILENAME)
        with open(path, "r", encoding="utf-8") as f:
            document = yaml.safe_load(f)
    except (OSError, ValueError):
        errors.append(f"{CONFIG_FILENAME} not found or unreadable in AFTERCARE_PLUGINS_CONFIG_LOCATION ({_config_dir()})")
        return None
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        errors.append(f"{CONFIG_FILENAME} is not valid YAML{where}")
        return None
    if not isinstance(document, dict) or not isinstance(document.get("plugins", None), list):
        errors.append(f"{CONFIG_FILENAME} must be a mapping with a 'plugins' list (it may be empty)")
        return None
    return document["plugins"]


def _build() -> RegistryState:
    errors, warnings, ui_errors, loaded = [], [], [], []
    raw_plugins = _read_config(errors)
    settings = EgressSettings.from_env()
    # Redeem links (CORE-08) are built on Web's public address. Required whenever
    # plugins are on, so a missing value shows up at startup rather than as a broken
    # link in someone's inbox.
    web_problem = web_url_problem()
    if web_problem:
        errors.append(web_problem)

    for index, raw in enumerate(raw_plugins or []):
        plugin = _parse_plugin(raw, index, settings, errors, warnings, ui_errors)
        if plugin:
            loaded.append(plugin)

    # Cross-plugin rules.
    names = [p.name for p in loaded]
    for duplicate in sorted({n for n in names if names.count(n) > 1}):
        errors.append(f"plugin {duplicate!r} is declared more than once")
    owners: dict = {}
    for p in loaded:
        for hold in p.owns_holds:
            owners.setdefault(hold, []).append(p.name)
    for hold, holders in sorted(owners.items()):
        if len(holders) > 1:
            errors.append(f"hold {hold!r} is owned by more than one plugin: {sorted(holders)}")
    tokens = [p.api_token.reveal() for p in loaded if p.api_token]
    if len(tokens) != len(set(tokens)):
        errors.append("two plugins share the same api_token_file contents; each needs its own token")

    return RegistryState(plugins=tuple(loaded), errors=tuple(errors), warnings=tuple(warnings),
                         ui_action_errors=tuple(ui_errors))


def _log(state: RegistryState) -> None:
    print(f"[PLUGINS] Plugin contract {contract.PLUGIN_CONTRACT_VERSION}; "
          f"{len(state.plugins)} plugin(s) loaded from {_config_dir()}")
    for p in state.plugins:
        subs = ", ".join(
            f"{s.event} ({s.mode}, {s.timeout_seconds:g}s"
            + (f", on_failure={s.on_failure})" if s.on_failure else ")")
            for s in p.subscriptions
        )
        holds = ", ".join(sorted(p.owns_holds)) or "none"
        sensitive = f"; receives {', '.join(sorted(p.sensitive_fields))}" if p.sensitive_fields else ""
        deletes = "; may delete never-admitted accounts" if p.may_delete_held_accounts else ""
        provider = ""
        if p.llm_provider:
            provider = (f"; llm provider ({p.llm_provider.timeout_seconds:g}s"
                        + (", default when ready)" if p.llm_provider.default_when_ready else ")"))
        scanner = "; app scanner" if p.app_scanner else ""
        print(f"[PLUGINS] {p.name}: {subs or 'no subscriptions'}; owns holds: {holds}"
              f"{sensitive}{deletes}{provider}{scanner}")
        for action in p.ui_actions:
            print(f"[PLUGINS] {p.name}: ui action {action.id} ({action.label!r})")
    for warning in state.warnings:
        print(f"[WARN] [PLUGINS] {warning}")
    for error in state.errors:
        print(f"[ERROR] [PLUGINS] {error}")
    for error in state.ui_action_errors:
        print(f"[ERROR] [PLUGINS] {error} (that action is not shown; nothing else is affected)")
    if state.errors:
        print(f"[ERROR] [PLUGINS] Registration is refused until the {len(state.errors)} problem(s) "
              f"above are fixed. Login and every other route are unaffected.")


def load() -> RegistryState:
    """(Re)read plugins.yaml and its secrets, log the outcome, and keep the result.

    Never raises: an unexpected failure becomes a config error, which blocks
    registration like any other.
    """
    global _state
    with _lock:
        try:
            state = _build()
        except Exception as e:
            state = RegistryState(errors=(f"unexpected error while loading plugins ({type(e).__name__})",))
        _log(state)
        _state = state
        return state


def state() -> RegistryState:
    """The loaded registry, loading it on first use. Empty when plugins are disabled."""
    if not plugins.enabled():
        return _EMPTY
    current = _state
    return current if current is not None else load()


def reset() -> None:
    """Forget the loaded registry, so the next lookup reloads it. For tests."""
    global _state
    with _lock:
        _state = None


# ---- lookups ----------------------------------------------------------------

def registration_blocked() -> bool:
    """True when plugins are enabled but their config has problems (fail closed)."""
    return bool(state().errors)


def get_subscribers(event: str, mode: str) -> list[Subscriber]:
    """Plugins subscribed to `event` in `mode`, in plugins.yaml order."""
    return [
        Subscriber(p, s)
        for p in state().plugins
        for s in p.subscriptions
        if s.event == event and s.mode == mode
    ]


def get_plugin(name: str) -> Optional[Plugin]:
    return next((p for p in state().plugins if p.name == name), None)


def get_llm_providers() -> list[Plugin]:
    """Plugins that declared llm_provider, in plugins.yaml order. Empty when plugins are off."""
    return [p for p in state().plugins if p.llm_provider]


def get_app_scanners() -> list[Plugin]:
    """Plugins that declared app_scanner, in plugins.yaml order. Empty when plugins are off."""
    return [p for p in state().plugins if p.app_scanner]


def get_ui_actions() -> list:
    """Every valid UI action, in plugins.yaml order. Empty when plugins are disabled."""
    return [action for p in state().plugins for action in p.ui_actions]


def get_ui_action(plugin: str, action_id: str):
    """One UI action by plugin name and id, or None."""
    return next((a for a in get_ui_actions() if a.plugin == plugin and a.id == action_id), None)


def plugin_owning_hold(hold: str) -> Optional[Plugin]:
    """The plugin allowed to place and lift `hold`, if any."""
    return next((p for p in state().plugins if hold in p.owns_holds), None)


def resolve_token(token: str) -> Optional[Plugin]:
    """The plugin whose api_token matches `token`, compared in constant time.

    Every plugin's token is compared, match or not, so timing does not reveal how
    many plugins there are or where the match sits.
    """
    if not token:
        return None
    presented = token.encode()
    match = None
    for p in state().plugins:
        if p.api_token and hmac.compare_digest(p.api_token.reveal(), presented):
            match = p
    return match
