"""UI actions: a button and a short form that a plugin declares and core draws (CORE-20).

A plugin lists `ui_actions` in its plugins.yaml entry. Web shows each as a pill next
to the Help button on every screen. Clicking it opens a dialog built from the
declared fields. What the user submits goes to that plugin, and only that plugin, as
`ui.action.submitted` through the outbox (CORE-21).

    ui_actions:
      - id: example_action              # ^[a-z0-9_]{1,32}$, unique within the plugin
        label: "📝 Example"            # the pill, <= 24 chars
        title: "Tell us something"      # the dialog heading, <= 80
        intro: "Optional line above the fields."        # <= 300
        note: "Optional small print below the fields."  # <= 300
        confirmation: "Thanks — sent."  # the toast, <= 120; may contain {email}
        fields:                         # 1-5
          - { name: kind, type: choice, label: "Type", default: a,
              options: [{value: a, label: "A"}, {value: b, label: "B"}] }
          - { name: body, type: text, label: "Message", required: true,
              min_length: 10, max_length: 2000, multiline: true }

Why a declared form rather than a page the plugin hosts: the user never leaves the
screen, the plugin needs no public URL and no way to learn who the user is, and core
attaches the verified user to what it delivers. The price is two field types.

Core knows nothing about what an action is for. All its wording comes from the
plugin, and is rendered as plain text, never HTML or markdown, so a plugin can't
inject markup into Web.

A bad declaration drops that action, logged as an [ERROR]. It doesn't block
registration, unlike the rest of plugins.yaml: a missing button isn't a policy gap.
"""

import re
import uuid
from dataclasses import dataclass
from typing import Optional

from plugins.events import ASYNC

EVENT = "ui.action.submitted"

MAX_ACTIONS_PER_PLUGIN = 3
MAX_FIELDS = 5
MAX_TEXT_LENGTH = 4000
MIN_OPTIONS, MAX_OPTIONS = 2, 6
LIMITS = {"label": 24, "title": 80, "intro": 300, "note": 300, "confirmation": 120}
FIELD_LABEL_LIMIT = 80
OPTION_LABEL_LIMIT = 40

_ID = re.compile(r"^[a-z0-9_]{1,32}$")
_SCREEN = re.compile(r"^[a-z0-9-]{1,64}$")
_ACTION_KEYS = {"id", "fields", *LIMITS}
_FIELD_KEYS = {"name", "type", "label", "required", "default", "options", "min_length", "max_length", "multiline"}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class Option:
    value: str
    label: str


@dataclass(frozen=True)
class Field:
    name: str
    type: str                       # "choice" or "text"
    label: str
    required: bool = False
    default: Optional[str] = None
    options: tuple = ()             # choice only
    min_length: int = 0             # text only
    max_length: int = MAX_TEXT_LENGTH
    multiline: bool = False


@dataclass(frozen=True)
class UiAction:
    plugin: str
    id: str
    label: str
    title: str
    fields: tuple
    intro: str = ""
    note: str = ""
    confirmation: str = ""

    def public(self) -> dict:
        """What Web needs to draw the pill and the dialog."""
        return {
            "plugin": self.plugin, "id": self.id, "label": self.label, "title": self.title,
            "intro": self.intro, "note": self.note,
            "fields": [
                {"name": f.name, "type": f.type, "label": f.label, "required": f.required,
                 "default": f.default, "options": [{"value": o.value, "label": o.label} for o in f.options],
                 "min_length": f.min_length, "max_length": f.max_length, "multiline": f.multiline}
                for f in self.fields
            ],
        }


# ---- parsing (called by registry.py) ------------------------------------------

def _copy(raw: dict, key: str, limit: int, where: str, errors: list, required: bool) -> str:
    value = raw.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        errors.append(f"{where}: {key} is required and must be text")
        return ""
    if len(value) > limit:
        errors.append(f"{where}: {key} is longer than {limit} characters")
    if _CONTROL.search(value) or "\n" in value:
        errors.append(f"{where}: {key} must be one line of plain text")
    return value.strip()


def _int(raw: dict, key: str, default: int, low: int, high: int, where: str, errors: list) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        errors.append(f"{where}: {key} must be a whole number from {low} to {high}")
        return default
    return value


def _parse_field(raw, where: str, errors: list) -> Optional[Field]:
    if not isinstance(raw, dict):
        errors.append(f"{where} must be a mapping")
        return None
    unknown = set(raw) - _FIELD_KEYS
    if unknown:
        errors.append(f"{where} has unknown keys {sorted(unknown)}")
    name = raw.get("name")
    if not isinstance(name, str) or not _ID.match(name):
        errors.append(f"{where}: name must match ^[a-z0-9_]{{1,32}}$")
    label = _copy(raw, "label", FIELD_LABEL_LIMIT, where, errors, required=True)
    required = raw.get("required", False)
    if not isinstance(required, bool):
        errors.append(f"{where}: required must be true or false")

    kind = raw.get("type")
    if kind == "choice":
        options_raw = raw.get("options")
        if not isinstance(options_raw, list) or not MIN_OPTIONS <= len(options_raw) <= MAX_OPTIONS:
            errors.append(f"{where}: a choice needs {MIN_OPTIONS} to {MAX_OPTIONS} options")
            return None
        options = []
        for index, option in enumerate(options_raw):
            here = f"{where}.options[{index}]"
            if not isinstance(option, dict) or set(option) - {"value", "label"}:
                errors.append(f"{here} must be {{value, label}}")
                continue
            value = option.get("value")
            if not isinstance(value, str) or not _ID.match(value):
                errors.append(f"{here}: value must match ^[a-z0-9_]{{1,32}}$")
                continue
            options.append(Option(value, _copy(option, "label", OPTION_LABEL_LIMIT, here, errors, required=True)))
        values = [o.value for o in options]
        if len(values) != len(set(values)):
            errors.append(f"{where}: option values must be unique")
        default = raw.get("default", values[0] if values else None)
        if default not in values:
            errors.append(f"{where}: default must be one of the option values")
        for key in ("min_length", "max_length", "multiline"):
            if key in raw:
                errors.append(f"{where}: {key} applies to text fields only")
        return Field(name, "choice", label, required is True, default, tuple(options))

    if kind == "text":
        if "options" in raw:
            errors.append(f"{where}: options applies to choice fields only")
        max_length = _int(raw, "max_length", MAX_TEXT_LENGTH, 1, MAX_TEXT_LENGTH, where, errors)
        min_length = _int(raw, "min_length", 0, 0, max_length, where, errors)
        multiline = raw.get("multiline", False)
        if not isinstance(multiline, bool):
            errors.append(f"{where}: multiline must be true or false")
        default = raw.get("default")
        if default is not None and (not isinstance(default, str) or len(default) > max_length):
            errors.append(f"{where}: default must be text of at most max_length characters")
        return Field(name, "text", label, required is True, default, (), min_length, max_length,
                     multiline is True)

    errors.append(f"{where}: type must be 'choice' or 'text'")
    return None


def _parse_action(raw, plugin: str, where: str, errors: list) -> Optional[UiAction]:
    before = len(errors)
    if not isinstance(raw, dict):
        errors.append(f"{where} must be a mapping")
        return None
    unknown = set(raw) - _ACTION_KEYS
    if unknown:
        errors.append(f"{where} has unknown keys {sorted(unknown)}")
    action_id = raw.get("id")
    if not isinstance(action_id, str) or not _ID.match(action_id):
        errors.append(f"{where}: id must match ^[a-z0-9_]{{1,32}}$")
    copy = {key: _copy(raw, key, limit, where, errors, required=key in ("label", "title"))
            for key, limit in LIMITS.items()}
    if "{" in copy["confirmation"].replace("{email}", ""):
        errors.append(f"{where}: confirmation may contain only the {{email}} placeholder")

    fields_raw = raw.get("fields")
    if not isinstance(fields_raw, list) or not 1 <= len(fields_raw) <= MAX_FIELDS:
        errors.append(f"{where}: fields must list 1 to {MAX_FIELDS} fields")
        fields_raw = []
    fields = [_parse_field(f, f"{where}.fields[{i}]", errors) for i, f in enumerate(fields_raw)]
    names = [f.name for f in fields if f]
    if len(names) != len(set(names)):
        errors.append(f"{where}: field names must be unique")

    if len(errors) > before:
        return None
    return UiAction(plugin=plugin, id=action_id, fields=tuple(fields), **copy)


def parse(raw, plugin: str, subscriptions: tuple, errors: list) -> tuple:
    """A plugin's ui_actions, minus any that are invalid. Problems go to `errors`."""
    if raw is None:
        return ()
    label = f"plugin {plugin!r}: ui_actions"
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ACTIONS_PER_PLUGIN:
        errors.append(f"{label} must list 1 to {MAX_ACTIONS_PER_PLUGIN} actions")
        return ()
    if not any(s.event == EVENT and s.mode == ASYNC for s in subscriptions):
        errors.append(f"{label} need an async subscription to {EVENT}, or nothing would "
                      f"receive what users submit; all of this plugin's actions are dropped")
        return ()
    actions = []
    for index, entry in enumerate(raw):
        action = _parse_action(entry, plugin, f"{label}[{index}]", errors)
        if action and any(a.id == action.id for a in actions):
            errors.append(f"{label}[{index}]: id {action.id!r} is used twice")
        elif action:
            actions.append(action)
    return tuple(actions)


# ---- submissions ------------------------------------------------------------------

class InvalidSubmission(ValueError):
    """The values don't fit the declaration. `problems` are shown to the user as-is."""

    def __init__(self, problems: list):
        super().__init__("; ".join(problems))
        self.problems = problems


def clean_screen(screen) -> Optional[str]:
    """The screen key Web sent, or None if it isn't one. Never a reason to refuse."""
    return screen if isinstance(screen, str) and _SCREEN.match(screen) else None


def validate(action: UiAction, values) -> dict:
    """The submitted values, checked against the declaration, as {field name: text}.

    Unknown field names are refused rather than dropped: they mean Web and the
    declaration disagree, and silently losing what someone typed would be worse.
    """
    if not isinstance(values, dict):
        raise InvalidSubmission(["The form was empty."])
    problems = []
    unknown = sorted(set(values) - {f.name for f in action.fields})
    if unknown:
        problems.append(f"Unexpected fields: {', '.join(map(str, unknown))}.")
    cleaned = {}
    for field in action.fields:
        value = values.get(field.name)
        if value is None or value == "":
            if field.required:
                problems.append(f"{field.label} is required.")
            elif field.type == "choice":
                cleaned[field.name] = field.default
            continue
        if not isinstance(value, str):
            problems.append(f"{field.label} must be text.")
            continue
        if field.type == "choice":
            if value not in {o.value for o in field.options}:
                problems.append(f"{field.label}: choose one of the options.")
            else:
                cleaned[field.name] = value
            continue
        text = value.strip()
        if field.required and not text:
            problems.append(f"{field.label} is required.")
        elif text and len(text) < field.min_length:
            problems.append(f"{field.label} needs at least {field.min_length} characters.")
        elif len(text) > field.max_length:
            problems.append(f"{field.label} can be at most {field.max_length} characters.")
        else:
            cleaned[field.name] = text
    if problems:
        raise InvalidSubmission(problems)
    return cleaned


def new_submission_id() -> str:
    return str(uuid.uuid4())


def confirmation_for(action: UiAction, email: str) -> str:
    return action.confirmation.replace("{email}", email) if action.confirmation else ""
