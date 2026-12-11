"""triage-api routes under `/api` (spec section 7).

Roles: viewer < operator < approver < admin. In demo mode (DEMO_MODE=true) anonymous visitors
get read-only viewer access; chaos, approvals and settings stay admin/approver-only (SEC-17).
State-changing requests need the CSRF header (SEC-09).
"""

# No `from __future__ import annotations`: FastAPI must resolve dependencies defined in closures.

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.common.auth.csrf import check_csrf
from app.common.auth.oauth import GitHubUser, OAuthConfig, make_auth_router
from app.common.auth.roles import Role, has_role
from app.common.auth.service_tokens import bearer
from app.common.errors import BadRequest, Forbidden, NotFound, Unauthorized, UpstreamError
from app.common.ids import new_id
from app.common.logging import get_logger
from app.common.sse import SSE_HEADERS, sse
from app.triage.api import service
from app.triage.api.alerts.intake import AnomalyIn, GrafanaAlertsIn, normalise_anomaly, normalise_grafana
from app.triage.context import TriageContext
from app.triage.events import StepEvent

log = get_logger(__name__)

HEARTBEAT_S = 15.0
SETTINGS_KEYS = ("kill_switch", "budgets")


@dataclass(frozen=True)
class Caller:
    id: str | None
    github_login: str | None
    role: str | None

    @property
    def anonymous(self) -> bool:
        return self.id is None


class ManualIncidentIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=4000)
    service: str | None = Field(default=None, max_length=80)


class ApproveIn(BaseModel):
    proposal_id: str
    proposal_hash: str = Field(min_length=64, max_length=64)


class RejectIn(ApproveIn):
    reason: str = Field(min_length=10, max_length=1000)


class PostmortemIn(BaseModel):
    markdown: str = Field(max_length=100_000)


class SettingsIn(BaseModel):
    kill_switch: bool | None = None
    budgets: dict[str, int] | None = None


class UserUpdateIn(BaseModel):
    role: Role | None = None
    slack_user_id: str | None = Field(default=None, max_length=40)


class ChaosIn(BaseModel):
    scenario: str | None = Field(default=None, pattern=r"^S\d{2}$")
    variant: str | None = Field(default=None, pattern=r"^(clean|noisy|compound)$")


def make_router(ctx: TriageContext) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["triage"])

    # ------------------------------------------------------------ auth
    async def upsert(user: GitHubUser) -> str:
        admin = (ctx.settings.triage_admin_github_login or "").strip().lower()
        role = "admin" if admin and user.github_login.lower() == admin else "viewer"
        async with ctx.engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO triage.users (id, github_login, email, role) VALUES (:id, :login, :email, :role) "
                        "ON CONFLICT (github_login) DO UPDATE SET email = COALESCE(EXCLUDED.email, triage.users.email), "
                        "role = CASE WHEN :role = 'admin' THEN 'admin' ELSE triage.users.role END RETURNING id"
                    ),
                    {"id": new_id(), "login": user.github_login, "email": user.email, "role": role},
                )
            ).one()
        return str(row[0])

    async def load_me(user_id: str) -> dict[str, Any] | None:
        async with ctx.engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT id, github_login, role FROM triage.users WHERE id = :id"), {"id": user_id}
                )
            ).first()
        return None if row is None else {"id": row[0], "github_login": row[1], "role": row[2]}

    router.include_router(
        make_auth_router(
            app_name="triage",
            prefix="/auth",
            root_path="/",
            codec=ctx.codec,
            oauth=OAuthConfig(
                ctx.settings.triage_github_client_id,
                ctx.settings.triage_github_client_secret,
                f"{ctx.service.public_url.rstrip('/')}/api/auth/callback",
            ),
            upsert_user=upsert,
            load_me=load_me,
            demo_mode=ctx.service.demo_mode,
            test_hook=ctx.settings.auth_test_hook and ctx.service.env != "prod",
        )
    )

    async def caller(request: Request) -> Caller:
        user_id = ctx.codec.user_id(request)
        if user_id is None:
            return Caller(None, None, None)
        me = await load_me(user_id)
        if me is None:
            return Caller(None, None, None)
        return Caller(str(me["id"]), str(me["github_login"]), str(me["role"]))

    def require(minimum: Role) -> Callable[[Request], Awaitable[Caller]]:
        async def dependency(request: Request) -> Caller:
            who = await caller(request)
            if who.anonymous:
                if minimum == "viewer" and ctx.service.demo_mode and request.method == "GET":
                    return Caller(None, None, "viewer")
                raise Unauthorized("Sign in to Triage")
            if not has_role(who.role, minimum):
                raise Forbidden(f"{minimum} role required")
            check_csrf(request, ctx.codec)
            return who

        return dependency

    viewer = require("viewer")
    operator = require("operator")
    approver = require("approver")
    admin = require("admin")

    # ------------------------------------------------------------ alert intake
    @router.post("/alerts/grafana", status_code=202)
    async def grafana_alerts(body: GrafanaAlertsIn, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        if not ctx.tokens.verify("alert_intake", bearer(request)):
            raise Unauthorized("Alert intake token required")
        results = [await ctx.intake.submit(normalise_grafana(a)) for a in body.alerts]
        return {"results": [{"incident_id": r.incident_id, "action": r.action, **r.details} for r in results]}

    @router.post("/alerts/anomaly", status_code=202)
    async def anomaly_alert(body: AnomalyIn, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        if not ctx.tokens.verify("detector", bearer(request)):
            raise Unauthorized("Detector token required")
        result = await ctx.intake.submit(normalise_anomaly(body))
        return {"incident_id": result.incident_id, "action": result.action, **result.details}

    # ------------------------------------------------------------ incidents
    @router.post("/incidents/manual", status_code=201)
    async def manual(body: ManualIncidentIn, who: Annotated[Caller, Depends(operator)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        result = await ctx.intake.manual(
            body.title, body.description, body.service, who.github_login or "unknown"
        )
        return {"incident_id": result.incident_id, **result.details}

    @router.get("/incidents")
    async def list_incidents(  # pyright: ignore[reportUnusedFunction]
        _: Annotated[Caller, Depends(viewer)],
        status: str | None = None,
        severity: str | None = None,
        service_name: Annotated[str | None, Query(alias="service")] = None,
        start: Annotated[datetime | None, Query(alias="from")] = None,
        end: Annotated[datetime | None, Query(alias="to")] = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        async with ctx.engine.connect() as conn:
            return await service.list_incidents(
                conn,
                status=status,
                severity=severity,
                service=service_name,
                start=start,
                end=end,
                cursor=cursor,
            )

    @router.get("/incidents/{incident_id}")
    async def get_incident(incident_id: str, _: Annotated[Caller, Depends(viewer)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            detail = await service.incident_detail(conn, incident_id)
        detail["trace_id"] = trace_id_for(detail["id"])
        return detail

    @router.get("/incidents/{incident_id}/steps")
    async def steps(  # pyright: ignore[reportUnusedFunction]
        incident_id: str, _: Annotated[Caller, Depends(viewer)], after_seq: int = 0, limit: int = 500
    ) -> dict[str, Any]:
        async with ctx.engine.connect() as conn:
            incident = await service.get_incident(conn, incident_id)
        events = await ctx.emitter.steps_after(str(incident["id"]), after_seq, min(max(limit, 1), 1000))
        return {
            "items": [e.as_dict() | {"event": e.sse_event} for e in events],
            "next_after_seq": events[-1].seq if events else after_seq,
        }

    @router.get("/incidents/{incident_id}/stream")
    async def stream(  # pyright: ignore[reportUnusedFunction]
        incident_id: str,
        _: Annotated[Caller, Depends(viewer)],
        last_event_id: Annotated[str | None, Header()] = None,
        after: int | None = None,
    ) -> StreamingResponse:
        async with ctx.engine.connect() as conn:
            incident = await service.get_incident(conn, incident_id)
        iid = str(incident["id"])
        try:
            start_seq = int(last_event_id) if last_event_id else (after or 0)
        except ValueError:
            start_seq = 0
        return StreamingResponse(
            event_stream(ctx, iid, start_seq), media_type="text/event-stream", headers=SSE_HEADERS
        )

    @router.get("/evidence/{evidence_id}")
    async def evidence(evidence_id: str, _: Annotated[Caller, Depends(viewer)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            return await service.get_evidence(conn, evidence_id)

    # ------------------------------------------------------------ approvals
    @router.post("/incidents/{incident_id}/approve", status_code=202)
    async def approve(
        incident_id: str, body: ApproveIn, who: Annotated[Caller, Depends(approver)]
    ) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        decided = await ctx.approvals.decide(
            incident_id=incident_id,
            proposal_id=body.proposal_id,
            proposal_hash=body.proposal_hash,
            user_id=str(who.id),
            channel="web",
            decision="approve",
            reason=None,
        )
        return {"approval_id": decided.approval_id, "decision": decided.decision}

    @router.post("/incidents/{incident_id}/reject", status_code=202)
    async def reject(
        incident_id: str, body: RejectIn, who: Annotated[Caller, Depends(approver)]
    ) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        decided = await ctx.approvals.decide(
            incident_id=incident_id,
            proposal_id=body.proposal_id,
            proposal_hash=body.proposal_hash,
            user_id=str(who.id),
            channel="web",
            decision="reject",
            reason=body.reason,
        )
        return {"approval_id": decided.approval_id, "decision": decided.decision}

    # ------------------------------------------------------------ postmortems
    @router.get("/incidents/{incident_id}/postmortem")
    async def get_postmortem(incident_id: str, _: Annotated[Caller, Depends(viewer)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            return await service.get_postmortem(conn, incident_id)

    @router.put("/incidents/{incident_id}/postmortem")
    async def put_postmortem(  # pyright: ignore[reportUnusedFunction]
        incident_id: str, body: PostmortemIn, who: Annotated[Caller, Depends(approver)]
    ) -> dict[str, Any]:
        async with ctx.engine.begin() as conn:
            incident = await service.get_incident(conn, incident_id)
            await service.save_postmortem(conn, str(incident["id"]), body.markdown)
            await service.audit(conn, who.github_login or "?", "postmortem.update", str(incident["id"]), {})
            return await service.get_postmortem(conn, str(incident["id"]))

    @router.post("/incidents/{incident_id}/postmortem/review")
    async def review_postmortem(
        incident_id: str, who: Annotated[Caller, Depends(approver)]
    ) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        writer = ctx.extra.get("memory_writer")
        async with ctx.engine.begin() as conn:
            incident = await service.get_incident(conn, incident_id)
            iid = str(incident["id"])
            pm = await service.get_postmortem(conn, iid)
            await conn.execute(
                text(
                    "UPDATE triage.postmortems SET reviewed_by = :u, reviewed_at = now() WHERE incident_id = :id"
                ),
                {"u": who.id, "id": iid},
            )
            await service.audit(conn, who.github_login or "?", "postmortem.review", iid, {})
        memory_id = await writer(incident, pm["markdown"]) if writer is not None else None
        await ctx.emitter.emit(
            iid, "system", "message", {"text": "Postmortem reviewed", "memory_item_id": memory_id}
        )
        return {"reviewed": True, "memory_item_id": memory_id}

    # ------------------------------------------------------------ replays, knowledge, eval
    @router.get("/replays")
    async def replays(_: Annotated[Caller, Depends(viewer)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            return await service.list_incidents(conn, replay_only=True, limit=50)

    @router.get("/knowledge")
    async def knowledge(  # pyright: ignore[reportUnusedFunction]
        _: Annotated[Caller, Depends(viewer)], kind: str | None = None, q: str | None = None
    ) -> dict[str, Any]:
        async with ctx.engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, kind, title, left(text, 600), payload, scenario_family, created_at, "
                        "CASE WHEN CAST(:q AS TEXT) IS NULL THEN 0 "
                        "ELSE ts_rank_cd(tsv, websearch_to_tsquery('english', :q)) END AS rank "
                        "FROM triage.memory_items WHERE (CAST(:kind AS TEXT) IS NULL OR kind = :kind) "
                        "AND (CAST(:q AS TEXT) IS NULL OR tsv @@ websearch_to_tsquery('english', :q)) "
                        "ORDER BY rank DESC, created_at DESC LIMIT 100"
                    ),
                    {"kind": kind or None, "q": q or None},
                )
            ).all()
        return {
            "items": [
                {
                    "id": r[0],
                    "kind": r[1],
                    "title": r[2],
                    "text_excerpt": r[3],
                    "payload": _public_payload(r[4]),
                    "scenario_family": None,
                    "created_at": r[6].isoformat(),
                }
                for r in rows
            ]
        }

    @router.get("/knowledge/{item_id}")
    async def knowledge_item(item_id: str, _: Annotated[Caller, Depends(viewer)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT id, kind, title, text, payload, created_at FROM triage.memory_items WHERE id = :id"
                    ),
                    {"id": item_id},
                )
            ).first()
            if row is None:
                raise NotFound("Knowledge item not found")
            used_by = (
                await conn.execute(
                    text(
                        "SELECT DISTINCT i.id, i.human_id, i.title FROM triage.agent_steps s "
                        "JOIN triage.incidents i ON i.id = s.incident_id WHERE s.step_type = 'tool_result' "
                        "AND s.content -> 'recalled_ids' ? :id LIMIT 50"
                    ),
                    {"id": item_id},
                )
            ).all()
        return {
            "id": row[0],
            "kind": row[1],
            "title": row[2],
            "text": row[3],
            "payload": _public_payload(row[4]),
            "created_at": row[5].isoformat(),
            "retrieved_by": [{"id": u[0], "human_id": u[1], "title": u[2]} for u in used_by],
        }

    @router.get("/eval/runs")
    async def eval_runs(_: Annotated[Caller, Depends(viewer)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, mode, config, git_sha, started_at, finished_at, summary FROM triage.eval_runs "
                        "ORDER BY started_at DESC LIMIT 200"
                    )
                )
            ).all()
        return {
            "items": [
                {
                    "id": r[0],
                    "mode": r[1],
                    "config": r[2],
                    "git_sha": r[3],
                    "started_at": r[4].isoformat(),
                    "finished_at": r[5].isoformat() if r[5] else None,
                    "summary": r[6],
                }
                for r in rows
            ]
        }

    @router.get("/eval/runs/{run_id}")
    async def eval_run(run_id: str, _: Annotated[Caller, Depends(viewer)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            run = (
                await conn.execute(
                    text(
                        "SELECT id, mode, config, git_sha, started_at, finished_at, summary FROM triage.eval_runs "
                        "WHERE id = :id"
                    ),
                    {"id": run_id},
                )
            ).first()
            if run is None:
                raise NotFound("Eval run not found")
            results = (
                await conn.execute(
                    text(
                        "SELECT id, scenario, variant, repeat, incident_id, scores, judge, human_label "
                        "FROM triage.eval_results WHERE run_id = :id ORDER BY scenario, variant, repeat"
                    ),
                    {"id": run_id},
                )
            ).all()
        return {
            "id": run[0],
            "mode": run[1],
            "config": run[2],
            "git_sha": run[3],
            "started_at": run[4].isoformat(),
            "finished_at": run[5].isoformat() if run[5] else None,
            "summary": run[6],
            "results": [
                {
                    "id": r[0],
                    "scenario": r[1],
                    "variant": r[2],
                    "repeat": r[3],
                    "incident_id": r[4],
                    "scores": r[5],
                    "judge": r[6],
                    "human_label": r[7],
                }
                for r in results
            ],
        }

    # ------------------------------------------------------------ chaos (proxy to the chaos runner)
    async def chaos_proxy(method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        url = ctx.extra.get("chaos_runner_url")
        if not url:
            raise UpstreamError(
                'No chaos runner is connected. Run `make chaos ARGS="serve"` on a laptop with CHAOS_ALLOWED=true '
                "and set CHAOS_RUNNER_URL, or use the chaos CLI directly.",
                {"connected": False},
            )
        token = ctx.extra.get("chaos_runner_token")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.request(method, f"{str(url).rstrip('/')}{path}", json=body, headers=headers)
        if resp.status_code >= 400:
            raise UpstreamError("The chaos runner refused the request", {"status": resp.status_code})
        return dict(resp.json())

    def chaos_guard(who: Caller) -> None:
        if ctx.service.demo_mode and who.role != "admin":
            raise Forbidden("Chaos is disabled in demo mode")

    @router.post("/chaos/inject")
    async def chaos_inject(body: ChaosIn, who: Annotated[Caller, Depends(admin)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        chaos_guard(who)
        if not body.scenario:
            raise BadRequest("scenario is required")
        result = await chaos_proxy("POST", "/inject", body.model_dump())
        async with ctx.engine.begin() as conn:
            await service.audit(
                conn, who.github_login or "?", "chaos.inject", body.scenario, body.model_dump()
            )
        return result

    @router.post("/chaos/reset")
    async def chaos_reset(who: Annotated[Caller, Depends(admin)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        chaos_guard(who)
        result = await chaos_proxy("POST", "/reset", None)
        async with ctx.engine.begin() as conn:
            await service.audit(conn, who.github_login or "?", "chaos.reset", None, {})
        return result

    @router.get("/chaos/status")
    async def chaos_status(who: Annotated[Caller, Depends(admin)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        chaos_guard(who)
        if not ctx.extra.get("chaos_runner_url"):
            return {"connected": False, "active": None}
        return {"connected": True, **(await chaos_proxy("GET", "/status", None))}

    # ------------------------------------------------------------ settings (admin)
    @router.get("/settings")
    async def get_settings(_: Annotated[Caller, Depends(admin)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            return await read_settings(conn)

    @router.put("/settings")
    async def put_settings(body: SettingsIn, who: Annotated[Caller, Depends(admin)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        changes = body.model_dump(exclude_none=True)
        async with ctx.engine.begin() as conn:
            for key, value in changes.items():
                await conn.execute(
                    text(
                        "INSERT INTO triage.settings (key, value, updated_by) VALUES (:k, CAST(:v AS JSONB), :u) "
                        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = :u, updated_at = now()"
                    ),
                    {"k": key, "v": json.dumps(value), "u": who.github_login},
                )
            await service.audit(conn, who.github_login or "?", "settings.update", None, changes)
            return await read_settings(conn)

    @router.get("/settings/integrations")
    async def integrations(_: Annotated[Caller, Depends(admin)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        if ctx.integrations is None:
            return {"items": []}
        return await ctx.integrations()

    @router.get("/settings/users")
    async def users(_: Annotated[Caller, Depends(admin)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, github_login, email, role, slack_user_id, created_at FROM triage.users ORDER BY github_login"
                    )
                )
            ).all()
        return {
            "items": [
                {
                    "id": r[0],
                    "github_login": r[1],
                    "email": r[2],
                    "role": r[3],
                    "slack_user_id": r[4],
                    "created_at": r[5].isoformat(),
                }
                for r in rows
            ]
        }

    @router.put("/settings/users/{user_id}")
    async def update_user(
        user_id: str, body: UserUpdateIn, who: Annotated[Caller, Depends(admin)]
    ) -> Response:  # pyright: ignore[reportUnusedFunction]
        changes = body.model_dump(exclude_none=True)
        if not changes:
            raise BadRequest("Nothing to change")
        sets = ", ".join(f"{k} = :{k}" for k in changes)
        async with ctx.engine.begin() as conn:
            result = await conn.execute(
                text(f"UPDATE triage.users SET {sets} WHERE id = :id"), {**changes, "id": user_id}
            )
            if result.rowcount == 0:  # type: ignore[attr-defined]
                raise NotFound("User not found")
            await service.audit(conn, who.github_login or "?", "user.update", user_id, changes)
        return Response(status_code=204)

    @router.get("/stats/overview")
    async def overview(_: Annotated[Caller, Depends(viewer)]) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.connect() as conn:
            return await service.stats_overview(conn)

    return router


def _public_payload(payload: Any) -> dict[str, Any]:
    """Memory payloads never expose the benchmark's scenario labels to the UI."""
    data = dict(payload or {})
    data.pop("scenario", None)
    return data


def trace_id_for(incident_id: str) -> str:
    from app.common.telemetry import incident_trace_id

    return format(incident_trace_id(incident_id), "032x")


async def read_settings(conn: Any) -> dict[str, Any]:
    rows = (await conn.execute(text("SELECT key, value, updated_by, updated_at FROM triage.settings"))).all()
    stored = {str(r[0]): r[1] for r in rows}
    return {"kill_switch": bool(stored.get("kill_switch", False)), "budgets": stored.get("budgets") or {}}


async def event_stream(ctx: TriageContext, incident_id: str, after_seq: int) -> AsyncIterator[str]:
    """Replay from the database after `after_seq`, then follow live events; heartbeat every 15 s."""
    queue = ctx.emitter.broadcaster.subscribe(incident_id)
    last = after_seq
    try:
        while True:  # replay in pages until caught up (events published meanwhile wait in the queue)
            backlog = await ctx.emitter.steps_after(incident_id, last, 500)
            for event in backlog:
                yield sse(event.sse_event, _event_data(event), event.seq)
                last = event.seq
            if len(backlog) < 500:
                break
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), HEARTBEAT_S)
            except TimeoutError:
                yield sse("heartbeat", {"at": datetime.now().astimezone().isoformat()})
                continue
            if event.seq <= last:
                continue  # already replayed
            if event.seq > last + 1:
                # Possible gap (a concurrent writer committed out of order): fill from the database.
                for missed in await ctx.emitter.steps_after(incident_id, last, 500):
                    if missed.seq < event.seq:
                        yield sse(missed.sse_event, _event_data(missed), missed.seq)
                        last = missed.seq
            yield sse(event.sse_event, _event_data(event), event.seq)
            last = event.seq
    finally:
        ctx.emitter.broadcaster.unsubscribe(incident_id, queue)


def _event_data(event: StepEvent) -> dict[str, Any]:
    if event.step_type == "status":
        return {
            "seq": event.seq,
            "status": event.content.get("status"),
            "at": event.content.get("at"),
            **event.as_dict(),
        }
    if event.step_type in ("hypothesis", "proposal"):
        return {**event.content, "seq": event.seq, "at": event.as_dict()["at"]}
    return event.as_dict()
