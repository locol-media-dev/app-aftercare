"""LLM-provider plugins: a plugin that writes text for users (CORE-53, contract 1.3).

Core has always built its LLM agents from rows in each user's `llms` table, calling a
provider's HTTP API with a key (llm.py). A provider plugin is the other way to write
text: an out-of-process service, declared by the operator in plugins.yaml with
`llm_provider:`, that core asks to generate. What sits behind it is the plugin's
business. It might be a vendor's command-line tool signed in to the owner's
subscription, or a local model server. Nothing in core knows which. This module
speaks only the contract.

Two provider calls, each a signed sync POST of the usual envelope (events.py):

- llm.status   {user_id, username}
               -> {ready, accepts_user, models: [{id, label}], message?}
- llm.generate {user_id, username, request_id, model, system, prompt, max_output_chars}
               -> {text} | {error: {code, message?}}

How a provider shows up for a user:

- **As LLMs they can choose.** Each model the provider lists becomes a virtual LLM id,
  `plugin:<plugin>/<model>`. It isn't stored in the user's `llms` table (so there's
  nothing to seed, migrate or delete), and it's resolved here whenever it's used.
  Choosing one is the same `user_settings.pipeline_llm_id` setting as choosing a row
  (llm_selection.py, CORE-23).
- **As the automatic default.** A provider declared with `default_when_ready: true`
  that answers ready and accepts the user becomes their LLM in use, unless they chose
  one themselves. Its first listed model is used. The first such provider in
  plugins.yaml order wins. The choice isn't stored, so it follows the provider's
  readiness in both directions.

Rules kept here:

- **Status answers are cached** per (plugin, user) for STATUS_TTL_SECONDS in process
  memory. Pipeline steps resolve the LLM in use on every call, and a status call per
  step would double the round trips. Memory is fine on a single replica (CLAUDE.md
  §4.8). With two replicas each would cache on its own, which is harmless. A failed
  generation that says "not ready" or "not allowed" drops the cached entry, so the
  next resolve asks again.
- **Plugin text is data.** Status messages and error messages go through
  plain_text.clean_message (one line, max 300 chars) before anyone sees them.
  A `failed` or `timeout` error never shows the plugin's text: an implementation
  may put a tool's raw stderr there, and that isn't for users (CORE-10).
- **Nothing is retried.** A usage limit resets in hours, not seconds, and a retried
  generation would spend the user's allowance twice.
- **This module logs nothing** beyond what delivery.deliver() logs: plugin, call,
  delivery id, outcome and elapsed time. Never a prompt or an answer. (llm.LLM.invoke
  prints the start of every prompt for every kind of LLM; that predates providers.)
"""

import asyncio
import json
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException

from plain_text import clean_message
from plugins import delivery, registry
from plugins.events import LlmGenerateRequested, LlmStatusRequested, build_envelope

PREFIX = "plugin:"
STATUS_CALL = "llm.status"
GENERATE_CALL = "llm.generate"
STATUS_TIMEOUT_SECONDS = 3
STATUS_TTL_SECONDS = 30
STATUS_MAX_BYTES = 64 * 1024
GENERATE_MAX_BYTES = 512 * 1024
MAX_OUTPUT_CHARS = 100_000
MAX_MODELS = 20
MODEL_LABEL_LIMIT = 60

_MODEL_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_LLM_ID = re.compile(r"^plugin:([a-z0-9-]{1,63})/([A-Za-z0-9._:-]{1,64})$")

ERROR_CODES = ("not_ready", "not_allowed", "usage_limit", "timeout", "failed")

# Shown when a provider gives no message of its own, or for codes whose message core
# never shows. Phrased for the person, never naming the plugin.
NOT_READY = "The AI provider isn't ready yet. Open Config Manager → 🤖 LLMs to see why."
NOT_ALLOWED = "This AI provider isn't available to your account. Choose another LLM in Config Manager."
USAGE_LIMIT = ("The AI provider's usage limit has been reached. Try again later, "
               "or choose another LLM in Config Manager.")
FAILED = "The AI request failed or timed out. Try this one again."


class ProviderUnavailable(HTTPException):
    """A provider call failed in a way the person should be told about.

    409, so REST callers get the detail and the MCP layer passes it through like any
    4xx string (mcp_server/context.py). The detail is always text this module chose
    or cleaned, never an exception message.
    """

    def __init__(self, detail: str):
        super().__init__(status_code=409, detail=detail)


@dataclass(frozen=True)
class Model:
    id: str
    label: str


@dataclass(frozen=True)
class ProviderStatus:
    reachable: bool
    ready: bool = False
    accepts_user: bool = False
    models: tuple = ()
    message: str = ""

    @property
    def usable(self) -> bool:
        return self.reachable and self.ready and self.accepts_user and bool(self.models)


UNREACHABLE = ProviderStatus(reachable=False, message="The AI provider isn't answering.")

_cache: dict = {}
_cache_lock = threading.Lock()


# ---- helpers ------------------------------------------------------------------

def llm_id(plugin_name: str, model_id: str) -> str:
    return f"{PREFIX}{plugin_name}/{model_id}"


def parse_llm_id(value: str) -> Optional[tuple]:
    """(plugin name, model id) for a provider LLM id, else None."""
    if not isinstance(value, str):
        return None
    match = _LLM_ID.match(value)
    return (match.group(1), match.group(2)) if match else None


def is_provider_id(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def username_for(user_id: str) -> Optional[str]:
    """The account's username from the shared DB, or None if the account is gone."""
    import shared_db
    with shared_db.connection() as conn:
        row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    return row[0] if row else None


def clear_cache() -> None:
    """Forget every cached status. For tests, and after a provider says it isn't ready."""
    with _cache_lock:
        _cache.clear()


def _forget(plugin_name: str, user_id: str) -> None:
    with _cache_lock:
        _cache.pop((plugin_name, user_id), None)


def _call(plugin, event: str, data, timeout: float, max_bytes: int) -> Optional[dict]:
    """One signed provider call. The JSON object it answered, or None on any failure."""
    delivery_id = str(uuid.uuid4())
    envelope = build_envelope(event, data, plugin, delivery_id=delivery_id)
    body = json.dumps(envelope, separators=(",", ":")).encode()
    result = delivery.deliver(plugin, event, delivery_id, body, timeout,
                              max_timeout=max(timeout, registry.MAX_TIMEOUT_SECONDS),
                              max_bytes=max_bytes)
    if not result.ok:
        return None
    try:
        answer = json.loads(result.body)
    except (ValueError, UnicodeDecodeError):
        answer = None
    if not isinstance(answer, dict):
        print(f"[PLUGINS] provider plugin={plugin.name} call={event} delivery={delivery_id} "
              f"outcome=invalid_answer")
        return None
    return answer


def _parse_models(raw) -> tuple:
    if not isinstance(raw, list):
        return ()
    models, seen = [], set()
    for entry in raw[:MAX_MODELS]:
        if not isinstance(entry, dict):
            continue
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not _MODEL_ID.match(model_id) or model_id in seen:
            continue
        seen.add(model_id)
        label = clean_message(entry.get("label"), MODEL_LABEL_LIMIT) or model_id
        models.append(Model(model_id, label))
    return tuple(models)


def _parse_status(answer: Optional[dict]) -> ProviderStatus:
    if answer is None or not isinstance(answer.get("ready"), bool) \
            or not isinstance(answer.get("accepts_user"), bool):
        return UNREACHABLE
    return ProviderStatus(
        reachable=True,
        ready=answer["ready"],
        accepts_user=answer["accepts_user"],
        models=_parse_models(answer.get("models")),
        message=clean_message(answer.get("message")),
    )


# ---- status -------------------------------------------------------------------

def status(plugin, user_id: str, username: Optional[str] = None) -> ProviderStatus:
    """The provider's answer for this user, cached for STATUS_TTL_SECONDS. Never raises."""
    key = (plugin.name, user_id)
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] > now:
            return cached[1]
    if username is None:
        username = username_for(user_id)
    if username is None:
        return ProviderStatus(reachable=True, message=NOT_ALLOWED)
    try:
        answer = _call(plugin, STATUS_CALL, LlmStatusRequested(user_id=user_id, username=username),
                       STATUS_TIMEOUT_SECONDS, STATUS_MAX_BYTES)
        result = _parse_status(answer)
    except Exception as e:  # a provider must never break the page that asked (§4.7)
        print(f"[PLUGINS] provider plugin={plugin.name} call={STATUS_CALL} outcome=unexpected_error:{type(e).__name__}")
        result = UNREACHABLE
    with _cache_lock:
        _cache[key] = (now + STATUS_TTL_SECONDS, result)
    return result


def provided_llms(user_id: str) -> list:
    """Everything the declared providers offer this user, for Config Manager.

    One entry per provider. `models` is empty when it isn't usable, and `message`
    says why.
    """
    providers = registry.get_llm_providers()
    if not providers:
        return []
    username = username_for(user_id)
    listing = []
    for plugin in providers:
        st = status(plugin, user_id, username)
        listing.append({
            "plugin": plugin.name,
            "ready": st.ready,
            "accepts_user": st.accepts_user,
            "reachable": st.reachable,
            "usable": st.usable,
            "default_when_ready": plugin.llm_provider.default_when_ready,
            "message": st.message,
            "models": [{"id": llm_id(plugin.name, m.id), "model": m.id, "label": m.label}
                       for m in st.models] if st.accepts_user else [],
        })
    return listing


def is_declared(value: str) -> bool:
    """Whether a provider LLM id names a declared provider (its model may still be unknown)."""
    parsed = parse_llm_id(value)
    return bool(parsed and registry.get_plugin(parsed[0]) and registry.get_plugin(parsed[0]).llm_provider)


def is_offered(value: str, user_id: str) -> bool:
    """Whether this provider LLM id is one the user can use right now."""
    parsed = parse_llm_id(value)
    if not parsed:
        return False
    plugin = registry.get_plugin(parsed[0])
    if not plugin or not plugin.llm_provider:
        return False
    st = status(plugin, user_id)
    return st.usable and any(m.id == parsed[1] for m in st.models)


def automatic_default(user_id: str) -> Optional[str]:
    """The provider LLM a user gets when they haven't chosen one, or None."""
    if not user_id:
        return None
    for plugin in registry.get_llm_providers():
        if not plugin.llm_provider.default_when_ready:
            continue
        st = status(plugin, user_id)
        if st.usable:
            return llm_id(plugin.name, st.models[0].id)
    return None


def unavailable_default_message(user_id: str) -> str:
    """Why an automatic-default provider isn't in use for this user ("" if there's none to explain)."""
    if not user_id:
        return ""
    for plugin in registry.get_llm_providers():
        if not plugin.llm_provider.default_when_ready:
            continue
        st = status(plugin, user_id)
        if st.usable:
            return ""
        if st.accepts_user or not st.reachable:
            return st.message or NOT_READY
    return ""


def describe(value: str, user_id: str) -> Optional[dict]:
    """The llms-row-shaped dict llm.get_llm() returns for a provider LLM id, or None."""
    parsed = parse_llm_id(value)
    if not parsed or not is_declared(value):
        return None
    plugin = registry.get_plugin(parsed[0])
    st = status(plugin, user_id) if user_id else UNREACHABLE
    label = next((m.label for m in st.models if m.id == parsed[1]), parsed[1])
    return {
        "id": value, "name": label, "APIstyle": "plugin", "APIkey": "", "APIurl": "",
        "model": parsed[1], "plugin": plugin.name,
    }


# ---- generate -----------------------------------------------------------------

@dataclass
class _Result:
    """What callers of llm.LLM.invoke() read: `.output`, like a pydantic-ai run result."""
    output: str

    def all_messages(self) -> list:
        return []


def _error_detail(error) -> str:
    code = error.get("code") if isinstance(error, dict) else None
    message = clean_message(error.get("message")) if isinstance(error, dict) else ""
    if code == "not_ready":
        return message or NOT_READY
    if code == "not_allowed":
        return message or NOT_ALLOWED
    if code == "usage_limit":
        return message or USAGE_LIMIT
    return FAILED


class PluginLLMAgent:
    """Stands in for a pydantic-ai Agent when the LLM in use is a provider plugin.

    llm.LLM builds one per request (§4.5) and calls run(prompt). It carries no state
    beyond the request.
    """

    def __init__(self, row: dict, system_prompt: str, user_id: Optional[str]):
        self.plugin_name = row["plugin"]
        self.model_id = row["model"]
        self.system_prompt = system_prompt or ""
        self.user_id = user_id
        # tests/test_config_profiles.py and DEBUG logs read .model on an agent.
        self.model = row["id"]

    async def run(self, prompt) -> _Result:
        plugin = registry.get_plugin(self.plugin_name)
        if not plugin or not plugin.llm_provider:
            raise ProviderUnavailable(NOT_READY)
        if not self.user_id:
            raise ProviderUnavailable(NOT_ALLOWED)
        username = username_for(self.user_id)
        if username is None:
            raise ProviderUnavailable(NOT_ALLOWED)
        data = LlmGenerateRequested(
            user_id=self.user_id, username=username, request_id=str(uuid.uuid4()),
            model=self.model_id, system=self.system_prompt, prompt=str(prompt),
            max_output_chars=MAX_OUTPUT_CHARS,
        )
        timeout = plugin.llm_provider.timeout_seconds
        try:
            # deliver() is blocking (httpx.Client); keep the event loop free. Its own
            # deadline bounds the call; wait_for is the belt to that brace.
            answer = await asyncio.wait_for(
                asyncio.to_thread(_call, plugin, GENERATE_CALL, data, timeout, GENERATE_MAX_BYTES),
                timeout=timeout * 2 + 5,
            )
        except asyncio.TimeoutError:
            answer = None
        if answer is None:
            raise ProviderUnavailable(FAILED)
        text = answer.get("text")
        if isinstance(text, str) and text.strip():
            if len(text) > MAX_OUTPUT_CHARS:
                raise ProviderUnavailable(FAILED)
            return _Result(text)
        error = answer.get("error")
        if isinstance(error, dict) and error.get("code") in ("not_ready", "not_allowed"):
            _forget(plugin.name, self.user_id)
        raise ProviderUnavailable(_error_detail(error))
