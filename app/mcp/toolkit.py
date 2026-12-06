"""What every MCP tool shares (spec section 8, "Common rules for every tool").

- `ToolResult` JSON: `{evidence_id, source, summary, truncated, notes, error}`.
- Errors are returned, not raised: `{"code": query_timeout|too_broad|not_found|upstream_error|bad_query, "hint"}`.
- Caps: window ≤ 6 h (clipped, with a note), ≤ 50 series, ≤ 500 log lines, ≤ 20 traces,
  diff ≤ 400 lines; upstream timeout 20 s.
- Redaction runs on the summary AND the full result before storage.
- The full result is stored as evidence (`store_evidence()`, capped at 64 KB) and its ID returned.
- Identical (tool, normalised args) within one incident return the cached result.
- `SUMMARISE_ENABLED=false` (ablation A4): `summary` is the raw result cut to 8,000 tokens.
- Every call is an `mcp.tool/<name>` span with `tool`, `incident_id`, `result_bytes`, `error_code`.
"""

from __future__ import annotations

import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from opentelemetry import trace
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.ids import new_id
from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.mcp.redact import redact

log = get_logger(__name__)
tracer = trace.get_tracer("app.mcp")

MAX_WINDOW = timedelta(hours=6)
MAX_SERIES = 50
MAX_LOG_LINES = 500
MAX_TRACES = 20
MAX_DIFF_LINES = 400
UPSTREAM_TIMEOUT_S = 20.0
FULL_RESULT_MAX_BYTES = 64 * 1024
RAW_SUMMARY_MAX_CHARS = 32_000  # ≈ 8,000 tokens
CACHE_SIZE = 512

ErrorCode = Literal["query_timeout", "too_broad", "not_found", "upstream_error", "bad_query", "no_data"]


class ToolError(BaseModel):
    code: ErrorCode
    hint: str


class ToolResult(BaseModel):
    evidence_id: str | None
    source: str
    summary: Any = Field(default_factory=dict)
    truncated: bool = False
    notes: list[str] = Field(default_factory=list)
    error: ToolError | None = None


class ToolFailure(Exception):
    """Raised inside a tool body; converted to an error ToolResult (errors are data)."""

    def __init__(self, code: ErrorCode, hint: str) -> None:
        super().__init__(hint)
        self.code: ErrorCode = code
        self.hint = hint


@dataclass
class Outcome:
    """What a tool body returns: the summary, the full result to store, and notes."""

    summary: Any
    full: Any
    finding: str
    notes: list[str] = field(default_factory=lambda: list[str]())
    truncated: bool = False
    link: str | None = None
    window: tuple[datetime, datetime] | None = None
    query: str = ""


def parse_time(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolFailure("bad_query", f"not an ISO-8601 time: {value!r}") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def clip_window(start: datetime | str, end: datetime | str, notes: list[str]) -> tuple[datetime, datetime]:
    s, e = parse_time(start), parse_time(end)
    if e <= s:
        raise ToolFailure("bad_query", "end must be after start")
    now = datetime.now(UTC)
    if e > now:
        e = now
    if e - s > MAX_WINDOW:
        s = e - MAX_WINDOW
        notes.append("window clipped to 6h")
    return s, e


def normalise_args(args: dict[str, Any]) -> str:
    def norm(v: Any) -> Any:
        if isinstance(v, str):
            return v.strip()
        if isinstance(v, datetime):
            return v.astimezone(UTC).replace(second=0, microsecond=0).isoformat()
        if isinstance(v, dict):
            return {k: norm(x) for k, x in sorted(v.items())}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if isinstance(v, list | tuple):
            return [norm(x) for x in v]  # pyright: ignore[reportUnknownVariableType]
        return v

    return json.dumps(norm(args), sort_keys=True, default=str)


def cap_json(value: Any, max_bytes: int = FULL_RESULT_MAX_BYTES) -> tuple[Any, bool]:
    raw = json.dumps(value, default=str)
    if len(raw.encode()) <= max_bytes:
        return value, False
    return {"truncated_json": raw.encode()[: max_bytes - 200].decode("utf-8", "ignore")}, True


class EvidenceStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def store(
        self,
        *,
        incident_id: str,
        source: str,
        tool: str,
        query: str,
        finding: str,
        summary: Any,
        full_result: Any,
        link: str | None,
        window: tuple[datetime, datetime] | None,
        suspicious: bool = False,
    ) -> str:
        """`store_evidence()` (spec section 7): redacted full result, capped at 64 KB."""
        evidence_id = f"ev_{new_id().replace('-', '')[:20]}"
        full, _ = cap_json(redact(full_result))
        async with self._engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO triage.evidence (id, incident_id, source, tool, query, finding, summary, full_result, "
                    "link, window_start, window_end, suspicious) VALUES (:id, :iid, :src, :tool, :q, :f, "
                    "CAST(:s AS JSONB), CAST(:full AS JSONB), :link, :ws, :we, :sus)"
                ),
                {
                    "id": evidence_id,
                    "iid": incident_id,
                    "src": source,
                    "tool": tool,
                    "q": redact(query)[:2000],
                    "f": redact(finding)[:1000],
                    "s": json.dumps(redact(summary), default=str),
                    "full": json.dumps(full, default=str),
                    "link": link,
                    "ws": window[0] if window else None,
                    "we": window[1] if window else None,
                    "sus": suspicious,
                },
            )
        return evidence_id


class ToolRuntime:
    """Shared by both servers for one incident: evidence storage, cache, spans, metrics."""

    def __init__(self, evidence: EvidenceStore, incident_id: str, *, summarise: bool = True) -> None:
        self.evidence = evidence
        self.incident_id = incident_id
        self.summarise = summarise
        self._cache: OrderedDict[str, ToolResult] = OrderedDict()

    async def run(
        self,
        tool: str,
        source: str,
        args: dict[str, Any],
        body: Callable[[list[str]], Awaitable[Outcome]],
    ) -> dict[str, Any]:
        key = f"{tool}:{normalise_args(args)}"
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key].model_dump(mode="json")
        started = time.perf_counter()
        notes: list[str] = []
        with tracer.start_as_current_span(f"mcp.tool/{tool}") as span:
            span.set_attributes({"tool": tool, "incident_id": self.incident_id})
            try:
                outcome = await body(notes)
                summary = outcome.summary if self.summarise else _raw_summary(outcome.full)
                summary = redact(summary)
                evidence_id = await self.evidence.store(
                    incident_id=self.incident_id,
                    source=source,
                    tool=tool,
                    query=outcome.query or normalise_args(args),
                    finding=outcome.finding,
                    summary=summary,
                    full_result=outcome.full,
                    link=outcome.link,
                    window=outcome.window,
                )
                result = ToolResult(
                    evidence_id=evidence_id,
                    source=source,
                    summary=summary,
                    truncated=outcome.truncated,
                    notes=[*notes, *outcome.notes],
                )
                error_code = "none"
            except ToolFailure as exc:
                result = ToolResult(
                    evidence_id=None,
                    source=source,
                    notes=notes,
                    error=ToolError(code=exc.code, hint=exc.hint),
                )
                error_code = exc.code
            except TimeoutError:
                result = ToolResult(
                    evidence_id=None,
                    source=source,
                    notes=notes,
                    error=ToolError(
                        code="query_timeout", hint="the upstream query took longer than 20 s; narrow it"
                    ),
                )
                error_code = "query_timeout"
            except Exception as exc:
                log.warning("mcp_tool_failed", tool=tool, error_type=type(exc).__name__)
                result = ToolResult(
                    evidence_id=None,
                    source=source,
                    notes=notes,
                    error=ToolError(
                        code="upstream_error", hint=f"{type(exc).__name__}: {str(redact(str(exc)))[:200]}"
                    ),
                )
                error_code = "upstream_error"
            payload = result.model_dump(mode="json")
            span.set_attributes(
                {"result_bytes": len(json.dumps(payload, default=str)), "error_code": error_code}
            )
        METRICS.add("triage_tool_calls", tool=tool, error_code=error_code)
        log.info(
            "mcp_tool_call",
            tool=tool,
            error_code=error_code,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        if result.error is None:
            self._cache[key] = result
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return payload


def _raw_summary(full: Any) -> Any:
    raw = json.dumps(full, default=str)
    if len(raw) <= RAW_SUMMARY_MAX_CHARS:
        return full
    return {"raw": raw[:RAW_SUMMARY_MAX_CHARS], "note": "raw result truncated to ~8000 tokens"}
