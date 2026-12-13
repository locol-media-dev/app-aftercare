"""D7 LLM configuration: a user's LLM rows, which one writes their content, and checking
that one works (04a §2.8 D7, §5).

The CRUD moved here from config_manager.py. Keys are Fernet-encrypted at rest and only
ever returned masked, last four characters visible (CLAUDE.md §4.4); a key that won't
decrypt is shown as UNREADABLE_KEY_PLACEHOLDER rather than failing the list.

test_llm() (POST /api/v2/llms/{id}:test, LLM-API-001) builds the agent exactly as a
generation would, from the stored row with any changed fields laid over it, asks for a
one-word reply, and saves nothing. It answers within TEST_TIMEOUT_SECONDS: an endpoint
that doesn't answer is `llm_unreachable`, a refusal of the key or model `llm_rejected`.
"""
import asyncio
from typing import Optional

from fastapi import HTTPException

from db_crypto import decrypt_or_none, encrypt_value
from domains.llm import repository

UNREADABLE_KEY_PLACEHOLDER = "(unreadable - re-enter this key)"
LLM_NOT_FOUND = "LLM not found."
TEST_TIMEOUT_SECONDS = 20
TEST_PROMPT = "Reply with the single word OK."


def _problem(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def mask_api_key(api_key):
    """Mask an API key so only the last 4 characters are visible."""
    if not api_key:
        return api_key
    if len(api_key) <= 4:
        return "•" * len(api_key)
    return "•" * (len(api_key) - 4) + api_key[-4:]


def _public(row: dict) -> dict:
    plaintext = decrypt_or_none(row.get("APIkey"))
    if plaintext is None:
        # stdout: no logging handlers are configured. Never log the value.
        print(f"[config] APIkey for LLM '{row['id']}' could not be decrypted; "
              f"the database encryption key may have changed")
        key = UNREADABLE_KEY_PLACEHOLDER
    else:
        key = mask_api_key(plaintext)
    return {**row, "APIkey": key}


def list_llms() -> list:
    return [_public(r) for r in repository.llm_rows()]


def get_llm(llm_id: str) -> dict:
    row = repository.llm_row(llm_id)
    if row is None:
        raise _problem(404, "llm_not_found", LLM_NOT_FOUND)
    return _public(row)


def create_llm(fields: dict) -> dict:
    """Add an LLM row. 422 invalid_url for a URL it may not use (llm_urls), 409 for a taken id."""
    from llm_urls import check_llm_url
    check_llm_url(fields.get("APIurl"))
    try:
        repository.insert_llm({**fields, "APIkey": encrypt_value(fields.get("APIkey"))})
    except repository.IntegrityError:
        raise _problem(409, "id_taken", f"An LLM with id '{fields['id']}' already exists.")
    return get_llm(fields["id"])


def update_llm(llm_id: str, fields: dict) -> dict:
    """Change the fields given. A URL is checked only when it changes."""
    from llm_urls import check_llm_url
    stored = repository.llm_row(llm_id)
    if stored is None:
        raise _problem(404, "llm_not_found", LLM_NOT_FOUND)
    if fields.get("APIurl") is not None:
        check_llm_url(fields["APIurl"], current=stored.get("APIurl"))
    columns = {k: v for k, v in fields.items() if v is not None and k in ("name", "APIstyle", "APIurl", "model")}
    if fields.get("APIkey") is not None:
        columns["APIkey"] = encrypt_value(fields["APIkey"])
    repository.update_llm(llm_id, columns)
    return get_llm(llm_id)


def delete_llm(llm_id: str) -> None:
    if repository.llm_row(llm_id) is None:
        raise _problem(404, "llm_not_found", LLM_NOT_FOUND)
    repository.delete_llm(llm_id)


def _status_of(exc: BaseException) -> Optional[int]:
    """An HTTP status somewhere in the exception chain (provider SDKs wrap them)."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        for attr in ("status_code", "status"):
            value = getattr(exc, attr, None)
            if isinstance(value, int):
                return value
        exc = exc.__cause__ or exc.__context__
    return None


async def test_llm(llm_id: str, changes: Optional[dict] = None) -> dict:
    """Check that an LLM answers, with `changes` laid over the stored row. Saves nothing.

    {ok: true, llm_id, model} when it replied; otherwise a problem: 404 llm_not_found,
    422 invalid_url, 502 llm_unreachable (no answer, wrong address, timeout) or
    502 llm_rejected (the provider refused the key or the model).
    """
    from llm import LLM, get_llm as load_config
    from llm_urls import check_llm_url
    from plugins import llm_provider
    changes = {k: v for k, v in (changes or {}).items() if v is not None}
    if llm_provider.is_provider_id(llm_id):
        from db_manager import get_current_user
        described = llm_provider.describe(llm_id, get_current_user())
        if described is None:
            raise _problem(404, "llm_not_found", LLM_NOT_FOUND)
        return {"ok": True, "llm_id": llm_id, "model": described.get("model")}
    if repository.llm_row(llm_id) is None:
        raise _problem(404, "llm_not_found", LLM_NOT_FOUND)
    config = load_config(llm_id)
    if changes.get("APIurl") is not None:
        check_llm_url(changes["APIurl"], current=config.get("APIurl"))
    config.update(changes)
    try:
        agent = LLM(llm_id, config=config)
        result = await asyncio.wait_for(agent.llm_agent.run(TEST_PROMPT), timeout=TEST_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise _problem(502, "llm_unreachable",
                       f"The LLM didn't answer within {TEST_TIMEOUT_SECONDS} seconds.")
    except HTTPException:
        raise
    except Exception as e:  # provider SDK errors: say which kind, never echo the key
        status = _status_of(e)
        print(f"[LLM] test of '{llm_id}' failed: {type(e).__name__} status={status}")
        if status in (401, 403, 404):
            raise _problem(502, "llm_rejected",
                           "The provider refused the key or the model name. Check both and try again.",
                           provider_status=status)
        if status is None:
            raise _problem(502, "llm_unreachable",
                           "Couldn't reach the LLM at that address. Check the URL and that the server is running.")
        raise _problem(502, "llm_error", f"The provider answered with an error (HTTP {status}).",
                       provider_status=status)
    reply = str(getattr(result, "output", "") or "")
    return {"ok": True, "llm_id": llm_id, "model": config.get("model"), "reply_chars": len(reply)}
