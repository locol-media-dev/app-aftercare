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

Payloads carry ids, username and email: the minimum the first plugins need. A future
event that would carry user content (survey answers, drafts) must justify that in its
own story. Every string here is untrusted data for the plugin (CLAUDE.md §4.6).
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
    deleted_by: str = Field(description="The plugin that requested it.")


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
    )
}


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
