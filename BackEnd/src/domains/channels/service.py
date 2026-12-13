"""D6 channels and templates: what a user's channels and drafting/editor templates may be,
and the changes to them (04a §2.8 D6, §5).

Moved out of config_manager.py (whose CRUD half is gone) so the /api/v2 routes and the
seed loaders share one set of rules. Validation rules for a channel's values live in
channels.py and for a template's placeholders in prompt.py, where the seed loaders use
them too.

Deleting a channel that post ideas use is refused with 409 `in_use` unless the caller
names another channel to move them to (`reassign_to`, CHAN-API-001): ideas store their
channel's id (step 4), so a deleted channel would leave them on none (BR-CHAN-02).
"""
import uuid
from typing import List, Optional

from fastapi import HTTPException

from domains.channels import repository


def _problem(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


CHANNEL_NOT_FOUND = "Channel not found."
TEMPLATE_NOT_FOUND = "Template not found."


# ---- channels ------------------------------------------------------------------------

def list_channels(enabled_only: bool = False) -> List[dict]:
    from channels import list_channels as _list
    return _list(enabled_only)


def get_channel(channel_id: str) -> dict:
    found = next((c for c in list_channels() if c["id"] == channel_id), None)
    if found is None:
        raise _problem(404, "channel_not_found", CHANNEL_NOT_FOUND)
    return found


def _check(channel_id: str, name: Optional[str], guidance: Optional[str], max_length: Optional[int]) -> None:
    from channels import validate_channel_fields
    problems = validate_channel_fields(name, guidance, max_length)
    if problems:
        raise _problem(422, "invalid_channel", " ".join(problems), problems=problems)
    if name is not None and repository.channel_name_taken(name, channel_id):
        raise _problem(409, "name_taken", f"A channel named '{name.strip()}' already exists.")


def create_channel(fields: dict) -> dict:
    """Add a channel. `id` is optional (a new UUID otherwise). 409 for a taken id or name."""
    from channels import encode_content_types
    channel_id = (fields.get("id") or "").strip() or str(uuid.uuid4())
    _check(channel_id, fields.get("name") or "", fields.get("guidance"), fields.get("max_length"))
    try:
        repository.insert_channel({
            "id": channel_id, "name": fields["name"].strip(), "description": fields.get("description"),
            "content_types": encode_content_types(fields.get("content_types")),
            "guidance": fields.get("guidance"), "max_length": fields.get("max_length") or None,
            "enabled": 0 if fields.get("enabled") is False else 1,
        }, fields.get("tags") or [])
    except repository.IntegrityError:
        raise _problem(409, "id_taken", f"A channel with id '{channel_id}' already exists.")
    return get_channel(channel_id)


def update_channel(channel_id: str, fields: dict) -> dict:
    """Change the fields given (absent ones stay). max_length 0 clears the limit."""
    from channels import encode_content_types
    if not repository.channel_exists(channel_id):
        raise _problem(404, "channel_not_found", CHANNEL_NOT_FOUND)
    _check(channel_id, fields.get("name"), fields.get("guidance"), fields.get("max_length"))
    columns = {}
    if fields.get("name") is not None:
        columns["name"] = fields["name"].strip()
    for key in ("description", "guidance"):
        if fields.get(key) is not None:
            columns[key] = fields[key]
    if fields.get("content_types") is not None:
        columns["content_types"] = encode_content_types(fields["content_types"])
    if "max_length" in fields and fields["max_length"] is not None:
        columns["max_length"] = fields["max_length"] or None
    if fields.get("enabled") is not None:
        columns["enabled"] = 1 if fields["enabled"] else 0
    repository.update_channel(channel_id, columns, fields.get("tags"))
    return get_channel(channel_id)


def delete_channel(channel_id: str, reassign_to: Optional[str] = None) -> dict:
    """Delete a channel. 409 `in_use` while ideas use it, unless reassign_to names another
    of the user's channels: then its ideas move there first. Returns {moved}."""
    from domains.campaigns import public as campaigns
    if not repository.channel_exists(channel_id):
        raise _problem(404, "channel_not_found", CHANNEL_NOT_FOUND)
    moved = 0
    in_use = campaigns.ideas_using_channel(channel_id)
    if in_use:
        if not reassign_to:
            raise _problem(409, "in_use",
                           f"{in_use} post idea{'s' if in_use != 1 else ''} use this channel. Move them to "
                           "another channel (reassign_to), delete them, or disable the channel instead.",
                           ideas=in_use)
        if reassign_to == channel_id or not repository.channel_exists(reassign_to):
            raise _problem(422, "invalid_reassign_to", "reassign_to must be another of your channels.")
        moved = campaigns.reassign_channel(channel_id, reassign_to)
    repository.delete_channel(channel_id)
    return {"id": channel_id, "moved": moved}


def templates_for_channel(channel: str) -> List[dict]:
    """The editor's templates for a channel named by id or name. 404 for neither."""
    from channels import find_channel
    from prompt import templates_for_channel as _for
    found = find_channel(channel)
    if found is None:
        raise _problem(404, "channel_not_found", CHANNEL_NOT_FOUND)
    return _for(found["id"])


# ---- templates -------------------------------------------------------------------------

def list_templates() -> List[dict]:
    return repository.template_rows()


def get_template(template_id: str) -> dict:
    found = next((t for t in list_templates() if t["id"] == template_id), None)
    if found is None:
        raise _problem(404, "template_not_found", TEMPLATE_NOT_FOUND)
    return found


def _check_template(template: Optional[str]) -> None:
    from prompt import unsafe_template_fields
    bad = unsafe_template_fields(template or "")
    if bad:
        raise _problem(422, "invalid_template",
                       f"Template placeholders can't use '.' or '[': {', '.join(bad)}. "
                       "Use a plain name such as {Title}.")


def create_template(fields: dict) -> dict:
    template_id = (fields.get("id") or "").strip() or str(uuid.uuid4())
    if not (fields.get("name") or "").strip():
        raise _problem(422, "invalid_template", "Give the template a name.")
    _check_template(fields.get("template"))
    try:
        repository.insert_template(template_id, fields["name"].strip(), fields.get("template") or "",
                                   fields.get("tags") or [])
    except repository.IntegrityError:
        raise _problem(409, "id_taken", f"A template with id '{template_id}' already exists.")
    return get_template(template_id)


def update_template(template_id: str, fields: dict) -> dict:
    if not repository.template_exists(template_id):
        raise _problem(404, "template_not_found", TEMPLATE_NOT_FOUND)
    if fields.get("template") is not None:
        _check_template(fields["template"])
    repository.update_template(template_id, fields.get("name"), fields.get("template"), fields.get("tags"))
    return get_template(template_id)


def delete_template(template_id: str) -> None:
    if not repository.template_exists(template_id):
        raise _problem(404, "template_not_found", TEMPLATE_NOT_FOUND)
    repository.delete_template(template_id)
