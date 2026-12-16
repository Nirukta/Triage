"""An investigation that fails on its last attempt must end, not stay "investigating" for ever."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.jobs import DEFAULT_MAX_ATTEMPTS, Job
from app.triage import worker
from app.triage.api import service
from app.triage.events import StepEmitter


@asynccontextmanager
async def _context(*_: Any) -> AsyncIterator[AsyncMock]:
    yield AsyncMock()


@pytest.mark.parametrize(
    ("attempts", "ends"), [(1, False), (DEFAULT_MAX_ATTEMPTS - 1, False), (DEFAULT_MAX_ATTEMPTS, True)]
)
async def test_only_the_last_failure_ends_the_incident(
    monkeypatch: pytest.MonkeyPatch, attempts: int, ends: bool
) -> None:
    set_status = AsyncMock()
    monkeypatch.setattr(worker, "incident_exists", AsyncMock(return_value=True))
    monkeypatch.setattr(worker, "incident_lock", _context)
    monkeypatch.setattr(service, "set_incident_status", set_status)
    engine = cast(AsyncEngine, SimpleNamespace(begin=_context))
    investigator = SimpleNamespace(investigate=AsyncMock(side_effect=RuntimeError("model is gone")))
    emitter = AsyncMock(spec=StepEmitter)
    job = Job(
        id=1, queue="triage", kind="triage.investigate", payload={"incident_id": "i1"}, attempts=attempts
    )

    with pytest.raises(RuntimeError):  # the queue still records the failure
        await worker.handle_investigate(engine, cast(worker.Investigator, investigator), emitter, job)

    assert set_status.await_count == int(ends)
    assert emitter.status.await_count == int(ends)
    if ends:
        assert set_status.await_args is not None
        assert set_status.await_args.args[1:] == ("i1", "inconclusive")
        assert "model is gone" in emitter.emit.await_args.args[3]["detail"]
