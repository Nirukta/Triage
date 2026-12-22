"""Background-task names must have an advisory lock key; job errors name the real exception."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from app.common.runner import leaf_errors
from app.common.tasks import LOCK_KEYS, TaskSpec


async def _noop(stop: object) -> None:
    return None


def test_every_lock_key_is_unique() -> None:
    assert len(set(LOCK_KEYS.values())) == len(LOCK_KEYS)


def test_known_task_name_is_accepted() -> None:
    assert TaskSpec("slack_socket", _noop).name == "slack_socket"  # type: ignore[arg-type]


def test_unknown_task_name_fails_at_construction() -> None:
    with pytest.raises(ValueError, match="no advisory lock key"):
        TaskSpec("not_a_task", _noop)  # type: ignore[arg-type]


def test_leaf_errors_unwraps_nested_groups() -> None:
    inner = KeyError("x")
    other = RuntimeError("boom")
    group = ExceptionGroup("outer", [ExceptionGroup("inner", [inner]), other])
    assert leaf_errors(group) == [inner, other]


def test_leaf_errors_plain_exception() -> None:
    exc = ValueError("v")
    assert leaf_errors(exc) == [exc]


def test_statement_kind_never_includes_parameters() -> None:
    from app.common.db import statement_kind

    assert statement_kind("SELECT id FROM quill.chunks WHERE user_id = $1") == "SELECT quill.chunks"
    assert statement_kind("UPDATE public.jobs SET status = 'x'") == "UPDATE public.jobs"
    assert statement_kind("INSERT INTO triage.audit_log (id) VALUES ($1)") == "INSERT triage.audit_log"
    assert statement_kind("") == "?"


async def test_runner_caps_concurrent_jobs_at_two() -> None:
    """SEC-11: at most 2 investigations run at once, however many jobs are queued."""
    from app.common.jobs import Job, JobQueue
    from app.common.runner import DEFAULT_CONCURRENCY, JobRunner

    assert DEFAULT_CONCURRENCY == 2
    pending = [Job(i, "triage", "triage.investigate", {}, 1) for i in range(6)]
    running = 0
    peak = 0
    done: list[int] = []
    release = asyncio.Event()

    class Queue:
        async def claim(self, _name: str) -> Job | None:
            return pending.pop(0) if pending else None

        async def complete(self, job_id: int) -> None:
            done.append(job_id)

        async def fail(self, *_: object, **__: object) -> None:
            return None

        async def heartbeat(self, *_: object) -> None:
            return None

        async def requeue_stale(self) -> int:
            return 0

    async def investigate(_job: Job) -> None:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await release.wait()
        running -= 1

    stop = asyncio.Event()
    runner = JobRunner(cast(JobQueue, Queue()), {"triage.investigate": investigate}, ["triage"])
    task = asyncio.create_task(runner.run(stop))
    await asyncio.sleep(0.3)
    assert peak == 2 and len(pending) == 4, "only two jobs may be claimed while two are running"
    release.set()
    for _ in range(100):
        if len(done) == 6:
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 5)
    assert sorted(done) == list(range(6))
    assert peak == 2


async def test_quill_jobs_log_as_quill_and_triage_jobs_as_triage() -> None:
    from app.common.jobs import Job, JobQueue
    from app.common.logging import current_service
    from app.common.runner import JobRunner

    pending = [Job(1, "quill", "k", {}, 1), Job(2, "triage", "k", {}, 1)]
    seen: dict[str, str | None] = {}
    stop = asyncio.Event()

    class Queue:
        async def claim(self, _name: str) -> Job | None:
            return pending.pop(0) if pending else None

        async def complete(self, job_id: int) -> None:
            return None

        async def heartbeat(self, job_id: int) -> None:
            return None

        async def requeue_stale(self) -> int:
            return 0

    async def handler(job: Job) -> None:
        seen[job.queue] = current_service()
        if len(seen) == 2:
            stop.set()

    runner = JobRunner(cast(JobQueue, Queue()), {"k": handler}, ["quill", "triage"])
    await asyncio.wait_for(runner.run(stop), 10)
    assert seen == {"quill": "quill-api", "triage": None}
