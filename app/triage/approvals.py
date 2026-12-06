"""Approve / reject a proposal (spec section 10, "Approval flow details").

Web, Slack and the benchmark harness all call `decide()`:
- the proposal must belong to the incident, be `awaiting_approval`, not expired, and the full
  `proposal_hash` must match (a changed proposal cannot reuse an old approval);
- the user's current role must be `approver` or `admin`, or channel `benchmark` by the
  `benchmark-bot` user while an evaluation run is active (ENV=prod), always audit-logged;
- reject requires a reason of at least 10 characters;
- a second decision on the same proposal is a 409.
The decision is written, audited, emitted as an `approval` step, and a `triage.resume` job
resumes the paused graph.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.auth.roles import has_role
from app.common.errors import BadRequest, Conflict, Forbidden, NotFound
from app.common.ids import new_id
from app.common.jobs import TRIAGE_QUEUE, enqueue
from app.common.logging import get_logger
from app.common.runner import with_trace
from app.triage.api import service
from app.triage.events import StepEmitter

log = get_logger(__name__)

RESUME = "triage.resume"
BENCHMARK_BOT = "benchmark-bot"
MIN_REASON = 10
Channel = Literal["web", "slack", "benchmark"]
Decision = Literal["approve", "reject"]


@dataclass(frozen=True)
class Decided:
    approval_id: str
    proposal_id: str
    decision: Decision


class Approvals:
    def __init__(self, engine: AsyncEngine, emitter: StepEmitter, *, env: str) -> None:
        self._engine = engine
        self._emitter = emitter
        self._env = env

    async def decide(
        self,
        *,
        incident_id: str,
        proposal_id: str,
        proposal_hash: str,
        user_id: str,
        channel: Channel,
        decision: Decision,
        reason: str | None,
    ) -> Decided:
        if decision == "reject" and len((reason or "").strip()) < MIN_REASON:
            raise BadRequest(f"A rejection needs a reason of at least {MIN_REASON} characters")
        approval_id = new_id()
        async with self._engine.begin() as conn:
            incident = await service.get_incident(conn, incident_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT id, incident_id, hash, status, expires_at, action, params FROM triage.proposals "
                        "WHERE id = :id FOR UPDATE"
                    ),
                    {"id": proposal_id},
                )
            ).first()
            if row is None or row[1] != incident["id"]:
                raise NotFound("Proposal not found for this incident", {"proposal_id": proposal_id})
            if not hmac.compare_digest(str(row[2]), proposal_hash):
                raise Conflict(
                    "The proposal changed; reload and review it again", {"proposal_id": proposal_id}
                )
            if row[3] != "awaiting_approval":
                raise Conflict(f"The proposal is already {row[3]}", {"status": row[3]})
            if row[4] <= datetime.now(UTC):
                raise Conflict("The proposal has expired", {"expires_at": row[4].isoformat()})

            user = (
                await conn.execute(
                    text("SELECT github_login, role FROM triage.users WHERE id = :id"), {"id": user_id}
                )
            ).first()
            if user is None:
                raise Forbidden("Unknown user")
            if channel == "benchmark":
                active_run = incident["eval_run_id"] is not None
                if user[0] != BENCHMARK_BOT or self._env != "prod" or not active_run:
                    raise Forbidden("Benchmark approvals are only for the benchmark bot during an eval run")
            elif not has_role(str(user[1]), "approver"):
                raise Forbidden("Approver role required")

            try:
                await conn.execute(
                    text(
                        "INSERT INTO triage.approvals (id, proposal_id, user_id, channel, decision, reason, proposal_hash) "
                        "VALUES (:id, :pid, :uid, :ch, :d, :r, :h)"
                    ),
                    {
                        "id": approval_id,
                        "pid": proposal_id,
                        "uid": user_id,
                        "ch": channel,
                        "d": decision,
                        "r": reason,
                        "h": proposal_hash,
                    },
                )
            except IntegrityError as exc:
                raise Conflict("This proposal was already decided") from exc
            await conn.execute(
                text("UPDATE triage.proposals SET status = :s WHERE id = :id"),
                {"s": "approved" if decision == "approve" else "rejected", "id": proposal_id},
            )
            await service.audit(
                conn,
                str(user[0]),
                f"proposal.{decision}",
                proposal_id,
                {"incident_id": incident["id"], "channel": channel, "reason": reason, "action": row[5]},
            )
            await enqueue(
                conn,
                TRIAGE_QUEUE,
                RESUME,
                with_trace({"incident_id": incident["id"], "approval_id": approval_id, "decision": decision}),
            )
        await self._emitter.emit(
            str(incident["id"]),
            "system",
            "approval",
            {
                "proposal_id": proposal_id,
                "decision": decision,
                "channel": channel,
                "by": user[0],
                "reason": reason,
            },
        )
        log.info("proposal_decided", decision=decision, channel=channel)
        return Decided(approval_id, proposal_id, decision)


EXPIRY_CHECK_S = 60.0


async def expire_proposals(engine: AsyncEngine, emitter: StepEmitter) -> int:
    """Mark proposals past `expires_at` as expired and resume their graphs with `expired`."""
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "UPDATE triage.proposals SET status = 'expired' WHERE status = 'awaiting_approval' "
                    "AND expires_at <= now() RETURNING id, incident_id"
                )
            )
        ).all()
        for pid, iid in rows:
            await service.audit(conn, "system", "proposal.expired", str(pid), {"incident_id": iid})
            await enqueue(conn, TRIAGE_QUEUE, RESUME, with_trace({"incident_id": iid, "decision": "expired"}))
    for pid, iid in rows:
        await emitter.emit(str(iid), "system", "approval", {"proposal_id": pid, "decision": "expired"})
    return len(rows)


async def run_expiry(engine: AsyncEngine, emitter: StepEmitter, stop: Any) -> None:
    """Background task (one instance, under the `proposal_expiry` advisory lock)."""
    from app.common.tasks import sleep_or_stop

    while not stop.is_set():
        try:
            n = await expire_proposals(engine, emitter)
            if n:
                log.info("proposals_expired", count=n)
        except Exception as exc:
            log.warning("proposal_expiry_failed", error_type=type(exc).__name__)
        await sleep_or_stop(stop, EXPIRY_CHECK_S)
