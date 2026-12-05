"""Periodic sampler task: the gauges the app exports itself (spec section 12) and housekeeping.

Every 15 s: refresh the quill-ops cache (so synchronous fault hooks see current switches), job
queue depth and oldest job age, DB pool use, process memory and CPU time; above MEMORY_ALERT_MB
an `ops_events` `memory_high` record (at most every 10 min). Every 60 s: documents by status and
`dependency_up` probes (database, the fallback LLM endpoint). Every 10 min: purge expired cache
entries.
"""

from __future__ import annotations

import asyncio
import time

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common import process
from app.common.db import pool_stats, system_scope
from app.common.jobs import QUILL_QUEUE, TRIAGE_QUEUE
from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.common.settings import LLMSettings, ServiceSettings
from app.common.tasks import sleep_or_stop
from app.quill.rag.cache import AnswerCache
from app.quill_ops.store import OpsStore

log = get_logger(__name__)

FAST_S = 15.0
SLOW_S = 60.0
PURGE_S = 600.0
MEMORY_EVENT_EVERY_S = 600.0
DOC_STATUSES = ("queued", "parsing", "chunking", "embedding", "ready", "failed", "quarantined")


async def probe_fallback(llm: LLMSettings, http: httpx.AsyncClient | None = None) -> bool:
    """True when the fallback provider's OpenAI-compatible `/models` endpoint answers."""
    if llm.groq_api_key is None:
        return False
    url = llm.fallback_base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {llm.groq_api_key.get_secret_value()}"}
    try:
        if http is not None:
            resp = await http.get(url, headers=headers, timeout=10)
        else:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(url, headers=headers)
    except httpx.HTTPError:
        return False
    return resp.status_code == 200


async def sample_queues(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT queue, count(*), COALESCE(EXTRACT(EPOCH FROM now() - min(run_after)), 0) "
                    "FROM jobs WHERE status = 'queued' AND run_after <= now() GROUP BY queue"
                )
            )
        ).all()
    found = {str(r[0]): (int(r[1]), float(r[2])) for r in rows}
    for queue in (QUILL_QUEUE, TRIAGE_QUEUE, *found):
        depth, age = found.get(queue, (0, 0.0))
        METRICS.set("quill_queue_depth", depth, queue=queue)
        METRICS.set("quill_queue_oldest_job_age", max(0.0, age), queue=queue)


async def sample_documents(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await system_scope(conn)
        rows = (
            await conn.execute(text("SELECT status, count(*) FROM quill.documents GROUP BY status"))
        ).all()
    counts = {str(r[0]): int(r[1]) for r in rows}
    for status in DOC_STATUSES:
        METRICS.set("quill_documents_by_status", counts.get(status, 0), status=status)


async def run_sampler(
    stop: asyncio.Event,
    *,
    engine: AsyncEngine,
    ops: OpsStore,
    cache: AnswerCache,
    service: ServiceSettings,
    llm: LLMSettings,
) -> None:
    last_slow = 0.0
    last_purge = time.monotonic()
    last_memory_event = 0.0
    while True:
        now = time.monotonic()
        try:
            await ops.refresh()
        except Exception as exc:
            log.warning("ops_refresh_failed", error_type=type(exc).__name__)
        try:
            await sample_queues(engine)
        except Exception as exc:
            log.warning("sample_failed", what="queues", error_type=type(exc).__name__)
        in_use, overflow = pool_stats(engine)
        METRICS.set("quill_db_pool_in_use", in_use, service="quill-api")
        METRICS.set("quill_db_pool_overflow", overflow, service="quill-api")
        METRICS.set("process_cpu_time", process.cpu_seconds())
        memory = process.memory_bytes()
        if memory is not None:
            METRICS.set("process_memory", memory)
            mb = memory / (1024 * 1024)
            if mb > service.memory_alert_mb and now - last_memory_event >= MEMORY_EVENT_EVERY_S:
                last_memory_event = now
                log.warning("memory_high", memory_mb=round(mb, 1), threshold_mb=service.memory_alert_mb)
                try:
                    await ops.record_service_event("memory_high", service.deploy_sha, f"{mb:.0f} MB")
                except Exception as exc:
                    log.warning("sample_failed", what="memory_event", error_type=type(exc).__name__)

        if now - last_slow >= SLOW_S:
            last_slow = now
            try:
                await sample_documents(engine)
                METRICS.set("dependency_up", 1, name="database")
            except Exception as exc:
                METRICS.set("dependency_up", 0, name="database")
                log.warning("sample_failed", what="documents", error_type=type(exc).__name__)
            up = await probe_fallback(llm)
            METRICS.set("dependency_up", 1 if up else 0, name="fallback")
        if now - last_purge >= PURGE_S:
            last_purge = now
            try:
                await cache.purge_expired()
            except Exception as exc:
                log.warning("sample_failed", what="cache_purge", error_type=type(exc).__name__)
        if await sleep_or_stop(stop, FAST_S):
            return
