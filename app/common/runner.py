"""The job runner (spec section 16): 2 concurrent jobs from the Postgres queue.

- Claims with `FOR UPDATE SKIP LOCKED` (`app/common/jobs.py`), round-robin over its queues.
- Sends a heartbeat every 15 s per running job; re-queues jobs whose heartbeat went stale
  (after a restart) once a minute.
- Each job runs in a `job.<kind>` span whose parent is the trace context stored in the payload
  under `_trace` when the job was enqueued.
- Failures are retried with backoff by the queue; `job_failed` is logged with the exception.
- On stop (SIGTERM): stop claiming, wait for running jobs (LangGraph nodes checkpoint), exit.
- Chaos S04 (`fault_runner_stall`): when `stall_check()` returns True the runner keeps its lock
  but stops claiming and stops logging `runner_heartbeat`, until the process restarts.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from typing import Any

from opentelemetry import propagate, trace

from app.common.jobs import HEARTBEAT_INTERVAL_S, QUILL_QUEUE, Job, JobQueue
from app.common.logging import get_logger, service_scope
from app.common.tasks import sleep_or_stop

log = get_logger(__name__)
tracer = trace.get_tracer("app.common.runner")

Handler = Callable[[Job], Awaitable[None]]
POLL_INTERVAL_S = 1.0
REQUEUE_EVERY_S = 60.0
RUNNER_HEARTBEAT_S = 60.0
DEFAULT_CONCURRENCY = 2
SERVICE_BY_QUEUE = {QUILL_QUEUE: "quill-api"}  # other queues log under the process default


def trace_carrier() -> dict[str, str]:
    """The current trace context, to store in a job payload under `_trace`."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def leaf_errors(exc: BaseException) -> list[BaseException]:
    """The innermost exceptions of a (possibly nested) exception group, so logs name the real
    error instead of "unhandled errors in a TaskGroup"."""
    if isinstance(exc, BaseExceptionGroup):
        subs: tuple[BaseException, ...] = exc.exceptions  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return [leaf for sub in subs for leaf in leaf_errors(sub)]
    return [exc]


class JobRunner:
    def __init__(
        self,
        queue: JobQueue,
        handlers: dict[str, Handler],
        queues: list[str],
        *,
        concurrency: int = DEFAULT_CONCURRENCY,
        stall_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self._queue = queue
        self._handlers = handlers
        self._queues = queues
        self._slots = asyncio.Semaphore(concurrency)
        self._stall_check = stall_check
        self._running: set[asyncio.Task[None]] = set()
        self._stalled = False
        self._next_queue = 0

    @property
    def stalled(self) -> bool:
        return self._stalled

    async def run(self, stop: asyncio.Event) -> None:
        last_requeue = 0.0
        last_heartbeat = 0.0
        log.info("runner_started", queues=self._queues)
        while not stop.is_set():
            if not self._stalled and self._stall_check is not None and await self._stall_check():
                self._stalled = True  # sticky until restart (S04)
                log.info("runner_lock_held", note="claiming paused")
            if self._stalled:
                if await sleep_or_stop(stop, POLL_INTERVAL_S * 5):
                    break
                continue

            now = time.monotonic()
            if now - last_heartbeat >= RUNNER_HEARTBEAT_S:
                log.info("runner_heartbeat", running=len(self._running))
                last_heartbeat = now
            if now - last_requeue >= REQUEUE_EVERY_S:
                with contextlib.suppress(Exception):
                    count = await self._queue.requeue_stale()
                    if count:
                        log.warning("jobs_requeued_stale", count=count)
                last_requeue = now

            claimed = await self._claim_one()
            if not claimed and await sleep_or_stop(stop, POLL_INTERVAL_S):
                break
        await self._drain()

    async def _claim_one(self) -> bool:
        if self._slots.locked():
            return False
        for _ in range(len(self._queues)):
            name = self._queues[self._next_queue % len(self._queues)]
            self._next_queue += 1
            try:
                job = await self._queue.claim(name)
            except Exception as exc:
                log.warning("runner_claim_failed", queue=name, error_type=type(exc).__name__)
                return False
            if job is not None:
                await self._slots.acquire()
                task = asyncio.create_task(self._execute(job), name=f"job-{job.id}")
                self._running.add(task)
                task.add_done_callback(self._running.discard)
                return True
        return False

    async def _execute(self, job: Job) -> None:
        with service_scope(SERVICE_BY_QUEUE.get(job.queue)):
            await self._execute_scoped(job)

    async def _execute_scoped(self, job: Job) -> None:
        try:
            handler = self._handlers.get(job.kind)
            heartbeat = asyncio.create_task(self._heartbeat(job.id))
            parent = propagate.extract(dict(job.payload.get("_trace") or {}))
            try:
                with tracer.start_as_current_span(f"job.{job.kind}", context=parent) as span:
                    span.set_attributes({"job.queue": job.queue, "job.attempt": job.attempts})
                    if handler is None:
                        raise LookupError(f"no handler for job kind {job.kind!r}")
                    await handler(job)
                await self._queue.complete(job.id)
            except asyncio.CancelledError:
                raise  # shutting down: the stale-heartbeat requeue picks it up after restart
            except Exception as exc:
                leaves = leaf_errors(exc)
                message = "; ".join(f"{type(e).__name__}: {e}" for e in leaves)
                retry = await self._queue.fail(job, message)
                log.error(
                    "job_failed",
                    kind=job.kind,
                    queue=job.queue,
                    job_id=job.id,
                    attempt=job.attempts,
                    will_retry=retry,
                    error_type=type(leaves[0]).__name__,
                    error=message[:500],
                )
            finally:
                heartbeat.cancel()
        finally:
            self._slots.release()

    async def _heartbeat(self, job_id: int) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL_S)
            with contextlib.suppress(Exception):
                await self._queue.heartbeat(job_id)

    async def _drain(self, timeout_s: float = 15.0) -> None:
        if self._running:
            _done, pending = await asyncio.wait(set(self._running), timeout=timeout_s)
            for task in pending:
                task.cancel()
        log.info("runner_stopped")


def with_trace(payload: dict[str, Any]) -> dict[str, Any]:
    """Payload plus the current trace context (call when enqueueing)."""
    return {**payload, "_trace": trace_carrier()}
