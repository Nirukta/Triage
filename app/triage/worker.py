"""triage-worker job handlers: `triage.investigate` and `triage.resume` (spec sections 9, 16).

Each job takes a per-incident Postgres advisory lock on its own connection, so two workers (or
an old and a new process during a deploy) never process the same incident at once; a job that
cannot get the lock is retried later by the queue. The runner's concurrency (2) caps concurrent
investigations.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.jobs import DEFAULT_MAX_ATTEMPTS, Job
from app.common.logging import get_logger
from app.triage.events import StepEmitter

log = get_logger(__name__)


class IncidentBusy(Exception):
    """Another worker holds this incident's lock; the queue retries the job later."""


class Investigator(Protocol):
    async def investigate(self, incident_id: str) -> None: ...

    async def resume(self, incident_id: str, payload: dict[str, Any]) -> None: ...


@asynccontextmanager
async def incident_lock(engine: AsyncEngine, incident_id: str) -> AsyncGenerator[None]:
    async with engine.connect() as conn:
        key = await conn.scalar(text("SELECT hashtext(:k)"), {"k": f"incident:{incident_id}"})
        got = await conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": key})
        await conn.commit()
        if not got:
            raise IncidentBusy(incident_id)
        try:
            yield
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            await conn.commit()


async def incident_exists(engine: AsyncEngine, incident_id: str) -> bool:
    async with engine.connect() as conn:
        return bool(
            await conn.scalar(
                text("SELECT EXISTS (SELECT 1 FROM triage.incidents WHERE id = :i)"), {"i": incident_id}
            )
        )


async def give_up(engine: AsyncEngine, emitter: StepEmitter, incident_id: str, exc: Exception) -> None:
    """End an investigation that failed on its last attempt, so it does not stay open for ever
    (an open incident also pauses the anomaly detector)."""
    from app.triage.api import service

    async with engine.begin() as conn:
        await service.set_incident_status(conn, incident_id, "inconclusive")
    await emitter.emit(
        incident_id,
        "system",
        "error",
        {"error": "investigation_failed", "detail": f"{type(exc).__name__}: {exc}"[:500]},
    )
    await emitter.status(incident_id, "inconclusive")
    log.error("investigation_gave_up", incident_id=incident_id, error_type=type(exc).__name__)


async def handle_investigate(
    engine: AsyncEngine, investigator: Investigator, emitter: StepEmitter, job: Job
) -> None:
    incident_id = str(job.payload["incident_id"])
    if not await incident_exists(engine, incident_id):
        log.warning("job_incident_missing", kind=job.kind, incident_id=incident_id)
        return  # deleted incident: retrying cannot help
    async with incident_lock(engine, incident_id):
        try:
            await investigator.investigate(incident_id)
        except Exception as exc:
            if job.attempts >= DEFAULT_MAX_ATTEMPTS:
                await give_up(engine, emitter, incident_id, exc)
            raise


async def handle_resume(engine: AsyncEngine, investigator: Investigator, job: Job) -> None:
    incident_id = str(job.payload["incident_id"])
    if not await incident_exists(engine, incident_id):
        log.warning("job_incident_missing", kind=job.kind, incident_id=incident_id)
        return
    async with incident_lock(engine, incident_id):
        await investigator.resume(incident_id, dict(job.payload))


class StubInvestigator:
    """Emits fake steps; used before the agents exist and in API tests."""

    def __init__(self, emitter: StepEmitter, engine: AsyncEngine, delay_s: float = 0.5) -> None:
        self._emitter = emitter
        self._engine = engine
        self._delay = delay_s

    async def investigate(self, incident_id: str) -> None:
        await self._set_status(incident_id, "investigating")
        for agent, step_type, content in (
            ("orchestrator", "node_start", {"node": "plan"}),
            ("orchestrator", "thought", {"text": "Stub: listing hypotheses"}),
            ("telemetry", "tool_call", {"tool": "query_logs", "args": {"service": "quill-api"}}),
            ("telemetry", "tool_result", {"tool": "query_logs", "summary": {"total_lines": 0}}),
            ("orchestrator", "node_end", {"node": "plan"}),
        ):
            await self._emitter.emit(incident_id, agent, step_type, content)  # type: ignore[arg-type]
            await asyncio.sleep(self._delay)
        await self._set_status(incident_id, "inconclusive")

    async def resume(self, incident_id: str, payload: dict[str, Any]) -> None:
        await self._emitter.emit(
            incident_id, "system", "message", {"text": "Stub resume", "payload": payload}
        )

    async def _set_status(self, incident_id: str, status: str) -> None:
        from app.triage.api import service

        async with self._engine.begin() as conn:
            await service.set_incident_status(conn, incident_id, status)
        await self._emitter.status(incident_id, status)
