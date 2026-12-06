"""StepEmitter and the in-memory broadcaster (spec section 9, "Events and tracing").

`emit_step()` writes a row to `agent_steps` (its `seq` is the SSE event id) and pushes the same
event to every live subscriber of that incident. SSE clients first replay rows after their
`Last-Event-ID` from the database, then follow the broadcaster, de-duplicating by `seq`, so a
disconnect and reconnect loses no events.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.ids import new_id
from app.common.logging import get_logger
from app.mcp.redact import redact

log = get_logger(__name__)

Agent = Literal["orchestrator", "telemetry", "changes", "single", "executor", "system"]
StepType = Literal[
    "node_start",
    "node_end",
    "thought",
    "tool_call",
    "tool_result",
    "message",
    "hypothesis",
    "status",
    "proposal",
    "approval",
    "action",
    "verification",
    "error",
]

# agent_steps.step_type -> SSE `event:` name (section 6)
SSE_EVENT = {"hypothesis": "hypothesis", "status": "status", "proposal": "proposal"}
QUEUE_SIZE = 1000


@dataclass(frozen=True)
class StepEvent:
    seq: int
    incident_id: str
    agent: str
    step_type: str
    content: dict[str, Any]
    tokens: int | None
    latency_ms: int | None
    trace_id: str | None
    at: datetime

    @property
    def sse_event(self) -> str:
        return SSE_EVENT.get(self.step_type, "step")

    def as_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "incident_id": self.incident_id,
            "agent": self.agent,
            "step_type": self.step_type,
            "content": self.content,
            "tokens": self.tokens or 0,
            "latency_ms": self.latency_ms or 0,
            "trace_id": self.trace_id,
            "at": self.at.isoformat().replace("+00:00", "Z"),
        }


class Broadcaster:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[StepEvent]]] = defaultdict(set)

    def subscribe(self, incident_id: str) -> asyncio.Queue[StepEvent]:
        queue: asyncio.Queue[StepEvent] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subscribers[incident_id].add(queue)
        return queue

    def unsubscribe(self, incident_id: str, queue: asyncio.Queue[StepEvent]) -> None:
        self._subscribers[incident_id].discard(queue)
        if not self._subscribers[incident_id]:
            del self._subscribers[incident_id]

    def publish(self, event: StepEvent) -> None:
        for queue in list(self._subscribers.get(event.incident_id, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A stalled client: drop it; it reconnects with Last-Event-ID and replays from the DB.
                self._subscribers[event.incident_id].discard(queue)

    def subscribers(self, incident_id: str) -> int:
        return len(self._subscribers.get(incident_id, ()))


_INSERT = text(
    "INSERT INTO triage.agent_steps (id, incident_id, agent, step_type, content, tokens, latency_ms, trace_id) "
    "VALUES (:id, :iid, :agent, :type, CAST(:content AS JSONB), :tokens, :latency, :trace) RETURNING seq, at"
)
STEP_COLUMNS = "seq, incident_id, agent, step_type, content, tokens, latency_ms, trace_id, at"


def row_to_event(row: Any) -> StepEvent:
    return StepEvent(
        seq=int(row[0]),
        incident_id=str(row[1]),
        agent=str(row[2]),
        step_type=str(row[3]),
        content=dict(row[4] or {}),
        tokens=row[5],
        latency_ms=row[6],
        trace_id=row[7],
        at=row[8],
    )


class StepEmitter:
    def __init__(self, engine: AsyncEngine, broadcaster: Broadcaster) -> None:
        self._engine = engine
        self.broadcaster = broadcaster
        # Called with every event, for every incident (the Slack bot). Must not block.
        self.listeners: list[Callable[[StepEvent], None]] = []

    async def emit(
        self,
        incident_id: str,
        agent: Agent,
        step_type: StepType,
        content: dict[str, Any],
        *,
        tokens: int | None = None,
        latency_ms: int | None = None,
    ) -> StepEvent:
        ctx = trace.get_current_span().get_span_context()
        trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else None
        params = {
            "id": new_id(),
            "iid": incident_id,
            "agent": agent,
            "type": step_type,
            # Tool results are redacted at the MCP boundary; this second pass covers what models
            # write (thoughts, reports, decisions), so a secret is never stored or streamed.
            "content": json.dumps(redact(content, user_content=False), default=str),
            "tokens": tokens,
            "latency": latency_ms,
            "trace": trace_id,
        }
        async with self._engine.begin() as conn:
            row = (await conn.execute(_INSERT, params)).one()
        event = StepEvent(
            int(row[0]),
            incident_id,
            agent,
            step_type,
            json.loads(str(params["content"])),
            tokens,
            latency_ms,
            trace_id,
            row[1],
        )
        self.broadcaster.publish(event)
        for listener in self.listeners:
            try:
                listener(event)
            except Exception as exc:  # a listener never breaks the investigation
                log.warning("step_listener_failed", error_type=type(exc).__name__)
        return event

    async def status(self, incident_id: str, status: str, **extra: Any) -> StepEvent:
        from datetime import UTC
        from datetime import datetime as dt

        return await self.emit(
            incident_id, "system", "status", {"status": status, "at": dt.now(UTC).isoformat(), **extra}
        )

    async def steps_after(self, incident_id: str, after_seq: int, limit: int = 500) -> list[StepEvent]:
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        f"SELECT {STEP_COLUMNS} FROM triage.agent_steps WHERE incident_id = :iid AND seq > :after "
                        "ORDER BY seq LIMIT :n"
                    ),
                    {"iid": incident_id, "after": after_seq, "n": limit},
                )
            ).all()
        return [row_to_event(r) for r in rows]
