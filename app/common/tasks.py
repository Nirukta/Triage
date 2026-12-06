"""Background tasks under Postgres advisory locks (spec section 16).

During a deploy the old and new processes overlap, so every singleton task (alert poller,
detector, loadgen, Slack, proposal expiry, job runner) runs only while its process holds that
task's advisory lock. All locks live on ONE dedicated connection (Supabase's free session pooler
allows few connections); if that connection drops, every task is cancelled and the supervisor
tries again.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from app.common.logging import get_logger

log = get_logger(__name__)

RETRY_S = 30.0
PING_S = 15.0

TaskFn = Callable[[asyncio.Event], Awaitable[None]]

# Advisory lock keys, one per task (any stable int64).
LOCK_KEYS: dict[str, int] = {
    "job_runner": 7_301_101,
    "alert_poller": 7_301_102,
    "detector": 7_301_103,
    "detector_nightly": 7_301_104,
    "loadgen": 7_301_105,
    "slack": 7_301_106,
    "proposal_expiry": 7_301_107,
    "ops_sampler": 7_301_108,
    "groundedness": 7_301_109,
    "slack_socket": 7_301_110,
}


@dataclass
class TaskSpec:
    name: str
    fn: TaskFn

    def __post_init__(self) -> None:
        if self.name not in LOCK_KEYS:  # fail at startup, not inside the supervisor loop
            raise ValueError(f"task {self.name!r} has no advisory lock key in LOCK_KEYS")


class TaskSupervisor:
    def __init__(self, url: URL | None, specs: list[TaskSpec]) -> None:
        self._url = url
        self._specs = specs
        self._stop = asyncio.Event()
        self._main: asyncio.Task[None] | None = None
        self.running: dict[str, asyncio.Task[None]] = {}

    def start(self) -> None:
        if self._specs:
            self._main = asyncio.create_task(self._supervise(), name="task-supervisor")

    async def stop(self, timeout_s: float = 20.0) -> None:
        """SIGTERM path: signal tasks to stop, give them time to finish, then cancel."""
        self._stop.set()
        tasks = list(self.running.values())
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=timeout_s)
            for task in pending:
                task.cancel()
        if self._main is not None:
            self._main.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._main

    async def _supervise(self) -> None:
        while not self._stop.is_set():
            try:
                if self._url is None:
                    await self._run_unlocked()
                else:
                    await self._run_locked(self._url)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("tasks.supervisor_error", error_type=type(exc).__name__)
            await self._cancel_all()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), RETRY_S)

    async def _run_unlocked(self) -> None:
        """No database (local runs): start every task without locks."""
        for spec in self._specs:
            self._launch(spec)
        await self._stop.wait()

    async def _run_locked(self, url: URL) -> None:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                while not self._stop.is_set():
                    for spec in self._specs:
                        task = self.running.get(spec.name)
                        if task is not None and not task.done():
                            continue
                        if await self._try_lock(conn, spec.name):
                            self._launch(spec)
                    await conn.execute(text("SELECT 1"))  # raises if the lock connection died
                    await conn.commit()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stop.wait(), PING_S)
        finally:
            await engine.dispose()

    @staticmethod
    async def _try_lock(conn: AsyncConnection, name: str) -> bool:
        got = await conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEYS[name]})
        await conn.commit()
        if got:
            log.info("tasks.lock_acquired", task=name)
        return bool(got)

    def _launch(self, spec: TaskSpec) -> None:
        async def wrapper() -> None:
            try:
                await spec.fn(self._stop)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error(
                    "tasks.crashed", task=spec.name, error_type=type(exc).__name__, error=str(exc)[:300]
                )

        self.running[spec.name] = asyncio.create_task(wrapper(), name=f"task-{spec.name}")

    async def _cancel_all(self) -> None:
        for task in self.running.values():
            task.cancel()
        for task in self.running.values():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.running.clear()


async def sleep_or_stop(stop: asyncio.Event, seconds: float) -> bool:
    """Sleep up to `seconds`; returns True if `stop` was set (the caller should exit)."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)
    return stop.is_set()
