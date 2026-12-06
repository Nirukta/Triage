from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.common.errors import NotFound, RateLimited, install_error_handlers
from app.common.logging import configure_logging, get_logger


class Body(BaseModel):
    n: int


def make_app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/missing")
    async def missing() -> None:
        raise NotFound("Document not found", {"id": "d1"})

    @app.get("/limited")
    async def limited() -> None:
        raise RateLimited("Too many questions", retry_after_s=120)

    @app.post("/body")
    async def body(_b: Body) -> None:
        return None

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret internals")

    return app


@pytest.fixture
def http() -> TestClient:
    return TestClient(make_app(), raise_server_exceptions=False)


def test_domain_error_uses_shared_format(http: TestClient) -> None:
    resp = http.get("/missing")
    assert resp.status_code == 404
    assert resp.json() == {
        "error": {"code": "not_found", "message": "Document not found", "details": {"id": "d1"}}
    }


def test_rate_limited_sets_retry_after(http: TestClient) -> None:
    resp = http.get("/limited")
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "120"
    assert resp.json()["error"]["code"] == "rate_limited"


def test_validation_and_unknown_routes(http: TestClient) -> None:
    resp = http.post("/body", json={"n": "x"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"
    assert http.get("/nope").json()["error"]["code"] == "not_found"


def test_unhandled_errors_do_not_leak_internals(http: TestClient) -> None:
    resp = http.get("/boom")
    assert resp.status_code == 500
    assert resp.json() == {
        "error": {"code": "internal_error", "message": "Internal server error", "details": {}}
    }


def test_log_lines_have_required_fields_and_redact_secret_keys(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("test-svc", deploy_sha="abc123")
    get_logger().info("startup", api_key="sk-live-123", grafana_token="glc_xyz", port=8000)
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    for key in ("ts", "level", "service", "event", "trace_id", "span_id", "deploy_sha"):
        assert key in line
    assert line["service"] == "test-svc"
    assert line["event"] == "startup"
    assert line["api_key"] == "[REDACTED:api_key]"
    assert line["grafana_token"] == "[REDACTED:grafana_token]"
    assert line["port"] == 8000
