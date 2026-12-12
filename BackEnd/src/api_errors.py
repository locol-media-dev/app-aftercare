"""Every error the API returns is RFC 9457 problem+json (step 2, GEN-API-003).

Before step 2 errors came in FastAPI's default shape ({"detail": ...}, application/json)
and a few as HTTP 200 with success:false. Now every HTTPException, validation failure,
rate-limit refusal and unhandled exception answers with

    Content-Type: application/problem+json
    {"type": "about:blank", "title": "Not Found", "status": 404,
     "detail": <what the route raised>, "code": "not_found"}

`detail` is passed through unchanged - a string, or the dict/list some routes raise
(myApps.py reads {"message", "problems"}) - so Web, the editor and plugins that read it
keep working. `code` is the stable, machine-readable part: the route's own code when it
gave one (a dict detail with "code", or a snake_case string detail such as
"account_on_hold"), otherwise one derived from the status.

An unhandled exception never shows its text (L-15): the client gets a reference id and
the log gets the traceback under the same id.
"""
import logging
import re
import uuid
from http import HTTPStatus
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

PROBLEM_JSON = "application/problem+json"

_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    410: "gone",
    413: "too_large",
    415: "unsupported_media_type",
    422: "validation_failed",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "unavailable",
    504: "timeout",
}

_SNAKE_CODE = re.compile(r"[a-z][a-z0-9_]{2,63}")


def code_for(status: int, detail: Any = None) -> str:
    if isinstance(detail, dict) and isinstance(detail.get("code"), str) and detail["code"]:
        return detail["code"]
    if isinstance(detail, str) and _SNAKE_CODE.fullmatch(detail):
        return detail
    return _CODES.get(status, "client_error" if status < 500 else "server_error")


def _title(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def problem_response(status: int, detail: Any = None, *, code: Optional[str] = None,
                     headers: Optional[dict] = None, **extra: Any) -> JSONResponse:
    body = {
        "type": "about:blank",
        "title": _title(status),
        "status": status,
        "detail": jsonable_encoder(detail) if detail is not None else _title(status),
        "code": code or code_for(status, detail),
    }
    body.update(extra)
    return JSONResponse(body, status_code=status, headers=headers, media_type=PROBLEM_JSON)


async def _http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    return problem_response(exc.status_code, exc.detail, headers=getattr(exc, "headers", None))


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = jsonable_encoder(exc.errors())
    problems = [
        {
            "field": ".".join(str(part) for part in err.get("loc", ()) if part != "body"),
            "message": err.get("msg", ""),
        }
        for err in errors
    ]
    # detail keeps FastAPI's list so existing readers see what they saw before.
    return problem_response(422, errors, problems=problems)


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    reference = uuid.uuid4().hex[:12]
    logger.exception("[ERROR] unhandled %s on %s %s (ref %s)",
                     type(exc).__name__, request.method, request.url.path, reference)
    return problem_response(500, "Something went wrong on our side.", reference=reference)


def install(app: FastAPI) -> None:
    """Register the handlers. The rate-limit handler is installed separately (main.py)
    because it needs slowapi's headers."""
    app.add_exception_handler(StarletteHTTPException, _http_exception)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unhandled)


def rate_limited(request: Request, exc: Exception, base_handler) -> JSONResponse:
    """Wrap slowapi's handler: keep its Retry-After / X-RateLimit headers, send a problem."""
    original = base_handler(request, exc)
    headers = {k: v for k, v in original.headers.items()
               if k.lower() not in ("content-length", "content-type")}
    return problem_response(429, f"Too many requests: {getattr(exc, 'detail', '')}".strip(": "),
                            headers=headers)
