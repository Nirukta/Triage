"""SEC-17 and SEC-09 per endpoint: who may call each Triage API route, with and without demo mode.

The app is built against the test database without its lifespan (no background tasks). Requests
that pass authorization use unknown ids or invalid bodies, so they stop at 404/422 and change
nothing. Users created here are deleted afterwards.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.auth.csrf import HEADER
from app.common.auth.sessions import SessionCodec
from app.common.ids import new_id
from app.common.settings import ServiceSettings
from app.main import create_app
from app.wiring import build_services

pytestmark = pytest.mark.integration

SECRET = "e2e-session-secret-" + "x" * 40
FAKE = "00000000-0000-7000-8000-000000000000"
ROLES = ("viewer", "operator", "approver", "admin")

# Every Triage route and the least role it needs. A new route fails `test_every_route_is_classified`
# until it is added here.
ROUTES: dict[tuple[str, str], str] = {
    ("POST", "/api/incidents/manual"): "operator",
    ("GET", "/api/incidents"): "viewer",
    ("GET", "/api/incidents/{incident_id}"): "viewer",
    ("GET", "/api/incidents/{incident_id}/steps"): "viewer",
    ("GET", "/api/incidents/{incident_id}/stream"): "viewer",
    ("GET", "/api/evidence/{evidence_id}"): "viewer",
    ("POST", "/api/incidents/{incident_id}/approve"): "approver",
    ("POST", "/api/incidents/{incident_id}/reject"): "approver",
    ("GET", "/api/incidents/{incident_id}/postmortem"): "viewer",
    ("PUT", "/api/incidents/{incident_id}/postmortem"): "approver",
    ("POST", "/api/incidents/{incident_id}/postmortem/review"): "approver",
    ("GET", "/api/replays"): "viewer",
    ("GET", "/api/knowledge"): "viewer",
    ("GET", "/api/knowledge/{item_id}"): "viewer",
    ("GET", "/api/eval/runs"): "viewer",
    ("GET", "/api/eval/runs/{run_id}"): "viewer",
    ("GET", "/api/stats/overview"): "viewer",
    ("POST", "/api/chaos/inject"): "admin",
    ("POST", "/api/chaos/reset"): "admin",
    ("GET", "/api/chaos/status"): "admin",
    ("GET", "/api/settings"): "admin",
    ("PUT", "/api/settings"): "admin",
    ("GET", "/api/settings/integrations"): "admin",
    ("GET", "/api/settings/users"): "admin",
    ("PUT", "/api/settings/users/{user_id}"): "admin",
}
# Authenticated some other way: service tokens (alert intake) and Slack signatures (SEC-08).
OTHER_AUTH = (
    "/api/auth/",
    "/api/alerts/",
    "/api/slack/",
    "/api/health",
    "/api/ready",
    "/api/docs",
    "/api/openapi",
)
# Bodies that fail validation, so an authorized call stops at 422 without side effects.
INVALID_BODY: dict[tuple[str, str], object] = {
    ("POST", "/api/incidents/manual"): {},
    ("POST", "/api/incidents/{incident_id}/approve"): {},
    ("POST", "/api/incidents/{incident_id}/reject"): {},
    ("PUT", "/api/incidents/{incident_id}/postmortem"): {},
    ("POST", "/api/chaos/inject"): {"scenario": "bad"},
    ("PUT", "/api/settings"): {"kill_switch": "not a bool"},
    ("PUT", "/api/settings/users/{user_id}"): {"role": "superuser"},
}
# Authorized calls not made: a stream never ends, and reset would act on a connected chaos runner.
NOT_CALLED_WHEN_ALLOWED = {("GET", "/api/incidents/{incident_id}/stream"), ("POST", "/api/chaos/reset")}
RANK = {r: i for i, r in enumerate(ROLES)}


def url(path: str) -> str:
    for name in ("{incident_id}", "{evidence_id}", "{item_id}", "{run_id}", "{user_id}"):
        path = path.replace(name, FAKE)
    return path


@dataclass
class Harness:
    app_routes: set[tuple[str, str]]
    client: httpx.AsyncClient
    sessions: dict[str, tuple[str, str]]  # role -> (session cookie, csrf)
    codec: SessionCodec

    async def call(
        self, method: str, path: str, role: str | None = None, *, csrf: bool = True, body: object = None
    ) -> httpx.Response:
        self.client.cookies.clear()
        headers: dict[str, str] = {}
        if role is not None:
            session, token = self.sessions[role]
            self.client.cookies.set(self.codec.session_cookie, session)
            self.client.cookies.set(self.codec.csrf_cookie, token)
            if csrf:
                headers[HEADER] = token
        kwargs: dict[str, object] = {"headers": headers}
        if method in {"POST", "PUT", "PATCH"}:
            kwargs["json"] = body if body is not None else INVALID_BODY.get((method, path), {})
        return await self.client.request(method, url(path), **kwargs)  # type: ignore[arg-type]


async def harness(
    engine: AsyncEngine, database_url: str, monkeypatch: pytest.MonkeyPatch, demo: bool
) -> AsyncIterator[Harness]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SESSION_SECRET_TRIAGE", SECRET)
    monkeypatch.setenv("SESSION_SECRET_QUILL", SECRET)
    service = ServiceSettings(env="test", demo_mode=demo)
    app = create_app(service, services=build_services(service, engine=engine))
    codec = SessionCodec("triage", SECRET, secure=False)
    tag = new_id()[-8:]
    ids = {role: new_id() for role in ROLES}
    async with engine.begin() as conn:
        for role, uid in ids.items():
            await conn.execute(
                text("INSERT INTO triage.users (id, github_login, role) VALUES (:id, :l, :r)"),
                {"id": uid, "l": f"authz-{role}-{tag}", "r": role},
            )
    # Included routers are nested in recent FastAPI versions; the OpenAPI document lists every route.
    routes = {
        (method.upper(), path)
        for path, ops in app.openapi()["paths"].items()
        if path.startswith("/api")
        for method in ops
    }
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield Harness(routes, client, {role: codec.issue(uid) for role, uid in ids.items()}, codec)
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM triage.users WHERE id = ANY(:ids)"), {"ids": list(ids.values())}
            )


@pytest.fixture
async def live(
    engine: AsyncEngine, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Harness]:
    async for h in harness(engine, database_url, monkeypatch, demo=False):
        yield h


@pytest.fixture
async def demo(
    engine: AsyncEngine, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Harness]:
    async for h in harness(engine, database_url, monkeypatch, demo=True):
        yield h


async def test_every_route_is_classified(live: Harness) -> None:
    triage = {
        (m, p) for m, p in live.app_routes if not p.startswith(OTHER_AUTH) and not p.startswith("/api/quill")
    }
    assert triage - set(ROUTES) == set(), "classify new routes in ROUTES"
    assert set(ROUTES) - live.app_routes == set(), "ROUTES lists a route the app no longer has"


async def test_anonymous_callers_are_refused_outside_demo_mode(live: Harness) -> None:
    for method, path in ROUTES:
        resp = await live.call(method, path)
        assert resp.status_code == 401, (method, path, resp.status_code)


async def test_demo_mode_is_read_only_for_anonymous_visitors(demo: Harness) -> None:
    for (method, path), role in ROUTES.items():
        if (method, path) in NOT_CALLED_WHEN_ALLOWED:
            continue
        resp = await demo.call(method, path)
        if method == "GET" and role == "viewer":
            assert resp.status_code in (200, 404), (method, path, resp.status_code)
        else:
            assert resp.status_code == 401, (method, path, resp.status_code)


@pytest.mark.parametrize("demo_mode", [False, True])
async def test_each_role_reaches_exactly_its_routes(
    engine: AsyncEngine, database_url: str, monkeypatch: pytest.MonkeyPatch, demo_mode: bool
) -> None:
    async for h in harness(engine, database_url, monkeypatch, demo=demo_mode):
        for (method, path), needed in ROUTES.items():
            for role in ROLES:
                allowed = RANK[role] >= RANK[needed]
                if allowed and (method, path) in NOT_CALLED_WHEN_ALLOWED:
                    continue
                resp = await h.call(method, path, role)
                if allowed:
                    assert resp.status_code in (200, 404, 422), (
                        role,
                        method,
                        path,
                        resp.status_code,
                        resp.text,
                    )
                else:
                    assert resp.status_code == 403, (role, method, path, resp.status_code)


async def test_state_changing_routes_need_the_csrf_header(live: Harness) -> None:
    for (method, path), needed in ROUTES.items():
        if method == "GET":
            continue
        resp = await live.call(method, path, "admin" if needed == "admin" else "approver", csrf=False)
        assert resp.status_code == 403, (method, path, resp.status_code)
        assert "CSRF" in resp.text


async def test_alert_intake_needs_its_service_token(live: Harness) -> None:
    """Valid bodies, so the 401 comes from the token check (SEC-08), not from validation."""
    bodies = {
        "/api/alerts/grafana": {"alerts": []},
        "/api/alerts/anomaly": {
            "fingerprint": "authz-test",
            "detected_at": "2026-11-01T12:00:00Z",
            "detector_version": "test",
            "signals": [],
        },
    }
    for path, body in bodies.items():
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            resp = await live.client.post(path, json=body, headers=headers)
            assert resp.status_code == 401, (path, headers, resp.status_code)
