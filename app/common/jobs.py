"""Postgres-backed job queue (spec sections 6 and 16): no Redis, no Arq.

Jobs live in the `jobs` table. Workers claim one job at a time with
`SELECT ... FOR UPDATE SKIP LOCKED`, send a heartbeat every 15 s while running, and either
complete it or fail it (re-queued with backoff until `max_attempts`). After a restart, jobs whose
heartbeat went stale are re-queued, so nothing is lost when Render restarts the process.

The runner loop (2 concurrent jobs, advisory lock, SIGTERM handling) is added with the app's
background tasks; this module holds only the queue operations so every module enqueues the same
way.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

HEARTBEAT_INTERVAL_S = 15
STALE_AFTER_S = 60  # 4 missed heartbeats
DEFAULT_MAX_ATTEMPTS = 3
RETRY_BASE_S = 10.0
RETRY_MAX_S = 600.0

# Queues used by the app (spec section 16).
QUILL_QUEUE = "quill"
TRIAGE_QUEUE = "triage"


@dataclass(frozen=True)
class Job:
    id: int
    queue: str
    kind: str
    payload: dict[str, Any]
    attempts: int  # including the current run


def retry_delay(attempts: int, base_s: float = RETRY_BASE_S, max_s: float = RETRY_MAX_S) -> timedelta:
    """Wait before the next run after `attempts` failed runs: 10 s, 20 s, 40 s, ... capped."""
    return timedelta(seconds=min(base_s * 2 ** max(attempts - 1, 0), max_s))


_ENQUEUE = text(
    "INSERT INTO jobs (queue, kind, payload, status, run_after) "
    "VALUES (:queue, :kind, CAST(:payload AS JSONB), 'queued', now() + :delay) RETURNING id"
)
_CLAIM = text(
    "UPDATE jobs SET status = 'running', attempts = attempts + 1, heartbeat_at = now() "
    "WHERE id = ("
    "  SELECT id FROM jobs WHERE queue = :queue AND status = 'queued' AND run_after <= now() "
    "  ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1"
    ") RETURNING id, queue, kind, payload, attempts"
)
_HEARTBEAT = text("UPDATE jobs SET heartbeat_at = now() WHERE id = :id AND status = 'running'")
_COMPLETE = text("UPDATE jobs SET status = 'done', last_error = NULL WHERE id = :id")
_RETRY = text(
    "UPDATE jobs SET status = 'queued', run_after = now() + :delay, last_error = :error WHERE id = :id"
)
_FAIL = text("UPDATE jobs SET status = 'failed', last_error = :error WHERE id = :id")
_REQUEUE_STALE = text(
    "UPDATE jobs SET status = 'queued', run_after = now() "
    "WHERE status = 'running' AND heartbeat_at < now() - :stale_after"
)


async def enqueue(
    conn: AsyncConnection,
    queue: str,
    kind: str,
    payload: dict[str, Any],
    delay: timedelta = timedelta(0),
) -> int:
    """Add a job inside the caller's transaction, so it commits with the caller's own writes."""
    result = await conn.execute(
        _ENQUEUE, {"queue": queue, "kind": kind, "payload": json.dumps(payload), "delay": delay}
    )
    return int(result.scalar_one())


class JobQueue:
    def __init__(self, engine: AsyncEngine, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> None:
        self._engine = engine
        self.max_attempts = max_attempts

    async def enqueue(
        self, queue: str, kind: str, payload: dict[str, Any], delay: timedelta = timedelta(0)
    ) -> int:
        async with self._engine.begin() as conn:
            return await enqueue(conn, queue, kind, payload, delay)

    async def claim(self, queue: str) -> Job | None:
        """Take the oldest ready job in `queue`, or None. Safe with many concurrent workers."""
        async with self._engine.begin() as conn:
            row = (await conn.execute(_CLAIM, {"queue": queue})).mappings().first()
        if row is None:
            return None
        payload = row["payload"]
        if isinstance(payload, str):  # asyncpg returns JSONB as text unless a codec is set
            payload = json.loads(payload)
        return Job(
            id=int(row["id"]),
            queue=str(row["queue"]),
            kind=str(row["kind"]),
            payload=cast(dict[str, Any], payload),
            attempts=int(row["attempts"]),
        )

    async def heartbeat(self, job_id: int) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(_HEARTBEAT, {"id": job_id})

    async def complete(self, job_id: int) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(_COMPLETE, {"id": job_id})

    async def fail(self, job: Job, error: str) -> bool:
        """Record a failed run. Returns True if the job will run again, False if it gave up."""
        retry = job.attempts < self.max_attempts
        async with self._engine.begin() as conn:
            if retry:
                await conn.execute(
                    _RETRY, {"id": job.id, "delay": retry_delay(job.attempts), "error": error[:2000]}
                )
            else:
                await conn.execute(_FAIL, {"id": job.id, "error": error[:2000]})
        return retry

    async def requeue_stale(self, stale_after: timedelta = timedelta(seconds=STALE_AFTER_S)) -> int:
        """Re-queue running jobs whose worker stopped sending heartbeats (e.g. after a restart)."""
        async with self._engine.begin() as conn:
            result = await conn.execute(_REQUEUE_STALE, {"stale_after": stale_after})
        return result.rowcount  # type: ignore[attr-defined]
