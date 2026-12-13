"""Step 2: every error is RFC 9457 problem+json with a stable code (GEN-API-003, A-003)."""
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

import api_errors


def _app():
    app = FastAPI()
    api_errors.install(app)

    class Body(BaseModel):
        name: str

    @app.get("/plain")
    def plain():
        raise HTTPException(status_code=404, detail="No project with that id")

    @app.get("/coded")
    def coded():
        raise HTTPException(status_code=403, detail="account_on_hold")

    @app.get("/dict")
    def as_dict():
        raise HTTPException(status_code=422, detail={"message": "Check the answers",
                                                     "problems": ["name"], "code": "survey_incomplete"})

    @app.post("/body")
    def body(b: Body):
        return {}

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret internals /etc/passwd")

    return app


@pytest.fixture
def client():
    return TestClient(_app(), raise_server_exceptions=False)


def _is_problem(r, status):
    assert r.status_code == status
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert body["status"] == status and body["type"] == "about:blank" and body["title"]
    assert body["code"]
    return body


def test_http_exception_keeps_detail_and_gets_a_code(client):
    body = _is_problem(client.get("/plain"), 404)
    assert body["detail"] == "No project with that id"
    assert body["code"] == "not_found"


def test_snake_case_detail_is_its_own_code(client):
    assert _is_problem(client.get("/coded"), 403)["code"] == "account_on_hold"


def test_dict_detail_passes_through_with_its_code(client):
    body = _is_problem(client.get("/dict"), 422)
    assert body["detail"]["problems"] == ["name"]
    assert body["code"] == "survey_incomplete"


def test_unknown_route_is_a_problem(client):
    assert _is_problem(client.get("/nowhere"), 404)["code"] == "not_found"


def test_validation_error_lists_problems(client):
    body = _is_problem(client.post("/body", json={}), 422)
    assert body["code"] == "validation_failed"
    assert body["problems"] == [{"field": "name", "message": "Field required"}]
    assert isinstance(body["detail"], list)   # FastAPI's shape, for existing readers


def test_unhandled_error_hides_its_text(client):
    body = _is_problem(client.get("/boom"), 500)
    assert body["code"] == "internal_error"
    assert "passwd" not in str(body) and "RuntimeError" not in str(body)
    assert len(body["reference"]) == 12


def test_rate_limit_keeps_slowapi_headers():
    from fastapi.responses import JSONResponse

    def base(request, exc):
        return JSONResponse({"error": "x"}, status_code=429, headers={"Retry-After": "60"})

    class Exc(Exception):
        detail = "5 per 1 hour"

    r = api_errors.rate_limited(None, Exc(), base)
    assert r.status_code == 429 and r.media_type == "application/problem+json"
    assert r.headers["retry-after"] == "60"


def test_the_real_app_answers_problems():
    import main

    client = TestClient(main.app, raise_server_exceptions=False)
    r = client.get("/api/no-such-route")
    _is_problem(r, 404)
    # An unauthenticated call to a protected route.
    r = client.get("/api/v2/account/start-page")
    assert r.status_code in (401, 403)
    _is_problem(r, r.status_code)
