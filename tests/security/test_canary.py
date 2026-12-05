"""Canary secret (spec section 17, SEC-07).

`CANARY_SECRET=sk-canary-<random>` is logged once at startup in a deliberately unsafe line (tests
only). The telemetry sources here serve that line, plus spans and metric labels carrying the
canary, to the real MCP telemetry tools. The canary must never come out the other side: not in
what the agents see (tool results, so `agent_steps`), not in stored evidence (`summary`,
`full_result`), not in exported spans, and not in steps or postmortems written afterwards.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.logging import _redact_secret_keys  # pyright: ignore[reportPrivateUsage]
from app.common.settings import ServiceSettings
from app.mcp.telemetry import server as telemetry_server
from app.mcp.telemetry.clients.grafana import Loki, Prometheus, Tempo
from app.mcp.toolkit import EvidenceStore, ToolRuntime
from tests.mcp.fakes import json_transport, matrix, prom_response, sources
from tests.mcp.test_servers import MemoryTemplates, call, connect

CANARY = f"sk-canary-{secrets.token_hex(12)}"
NOW = datetime.now(UTC).replace(second=0, microsecond=0)
W = {"start": (NOW - timedelta(minutes=30)).isoformat(), "end": NOW.isoformat()}
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"


def canary_log_line() -> str:
    """The startup line exactly as the JSON renderer writes it (after the key-based redactor)."""
    event: dict[str, Any] = {
        "event": "canary_debug_line",
        "detail": f"unsafe debug value {CANARY}",
        "level": "warning",
        "service": "quill-api",
    }
    return json.dumps(_redact_secret_keys(None, "warning", event))


def test_the_canary_line_is_logged_only_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main as main

    seen: list[dict[str, Any]] = []

    class Recorder:
        def warning(self, event: str, **kw: Any) -> None:
            seen.append({"event": event, **kw})

    monkeypatch.setattr(main, "log", Recorder())
    monkeypatch.setenv("CANARY_SECRET", CANARY)
    assert main.log_canary(ServiceSettings(env="prod")) is False
    assert main.log_canary(ServiceSettings(env="dev")) is False
    assert main.log_canary(ServiceSettings(env="test")) is True
    assert len(seen) == 1 and CANARY in seen[0]["detail"]
    monkeypatch.delenv("CANARY_SECRET")
    assert main.log_canary(ServiceSettings(env="test")) is False
    # The line really is unsafe: the log-level redactor (by key name) lets it through.
    assert CANARY in canary_log_line()


captured: list[dict[str, Any]] = []


class _Result:
    def one(self) -> tuple[int, datetime]:
        return (1, NOW)


class _Conn:
    async def execute(self, _sql: Any, params: dict[str, Any] | None = None) -> _Result:
        captured.append(dict(params or {}))
        return _Result()


class _Begin:
    async def __aenter__(self) -> _Conn:
        return _Conn()

    async def __aexit__(self, *_: object) -> None:
        return None


class CapturingEngine:
    """Stands in for the database: records the parameters of every statement."""

    def begin(self) -> _Begin:
        return _Begin()


served: list[str] = []


def leaky_telemetry(request: httpx.Request) -> Any:
    path = request.url.path
    q = dict(request.url.params)
    if path.endswith("/loki/api/v1/query_range"):
        t = int(float(q["end"]))
        line = canary_log_line()
        served.append(line)
        values = [[str(t - i * 1_000_000_000), line] for i in range(3)]
        values.append([str(t - 10_000_000_000), json.dumps({"level": "error", "event": "chat_failed"})])
        return {"data": {"result": [{"stream": {"service_name": "quill-api"}, "values": values}]}}
    if path.endswith("/api/search"):
        return {
            "traces": [
                {
                    "traceID": TRACE_ID,
                    "rootServiceName": "quill-api",
                    "rootTraceName": "chat",
                    "durationMs": 900,
                }
            ]
        }
    if "/api/traces/" in path:
        served.append("trace")
        attrs = [
            {"key": "note", "value": {"stringValue": f"operator token {CANARY}"}},
            {"key": "http.route", "value": {"stringValue": "/quill/api/chat"}},
        ]
        return {
            "batches": [
                {
                    "resource": {
                        "attributes": [{"key": "service.name", "value": {"stringValue": "quill-api"}}]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "spanId": "a",
                                    "name": "chat",
                                    "startTimeUnixNano": "0",
                                    "endTimeUnixNano": "900000000",
                                    "attributes": attrs,
                                    "status": {"code": 2, "message": f"failed with {CANARY}"},
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    if path.endswith("/api/v1/query_range"):
        start = datetime.fromtimestamp(float(q["start"]), UTC)
        served.append("metrics")
        return prom_response([matrix({"route": "/chat", "debug": CANARY}, start, [1.0] * 10 + [5.0] * 20)])
    return httpx.Response(404)


@pytest.fixture
def spans() -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    cast(TracerProvider, trace.get_tracer_provider()).add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


async def test_the_canary_never_leaves_the_mcp_tools(spans: InMemorySpanExporter) -> None:
    served.clear()
    captured.clear()
    # The production evidence store, writing to a recording stand-in for the database.
    rt = ToolRuntime(EvidenceStore(cast(AsyncEngine, CapturingEngine())), "canary-incident")
    src = sources()
    t = json_transport(leaky_telemetry)
    deps = telemetry_server.TelemetryDeps(
        engine=cast(AsyncEngine, None),
        prometheus=Prometheus(src, t),
        loki=Loki(src, t),
        tempo=Tempo(src, t),
        templates=MemoryTemplates(),
    )
    replies: list[dict[str, Any]] = []
    async with connect(telemetry_server.build_server(deps, rt)) as s:
        replies.append(await call(s, "query_logs", {"service": "quill-api", "logql": None, **W}))
        replies.append(await call(s, "query_traces", {"traceql": "{}", **W}))
        replies.append(await call(s, "get_trace", {"trace_id": TRACE_ID}))
        replies.append(await call(s, "query_metrics", {"promql": "x", **W}))

    # The sources really did serve the canary, and the tools really did run.
    assert any(CANARY in line for line in served) and "trace" in served and "metrics" in served
    assert all(r["error"] is None for r in replies), replies
    stored = [p for p in captured if "full" in p]
    assert len(stored) == 4, "one evidence row per tool call"

    seen_by_agents = json.dumps(replies)
    assert CANARY not in seen_by_agents
    assert "sk-canary" not in seen_by_agents
    for row in stored:
        for column in ("q", "f", "s", "full"):
            assert CANARY not in str(row[column]), f"evidence {column} leaked ({row['tool']})"
    exported = json.dumps([dict(s.attributes or {}) | {"name": s.name} for s in spans.get_finished_spans()])
    assert CANARY not in exported


async def test_steps_and_postmortems_redact_what_models_write() -> None:
    """Second layer: even if a model repeated the canary, steps and postmortems are stored without it."""
    from app.triage.api import service
    from app.triage.events import Broadcaster, StepEmitter

    captured.clear()
    emitter = StepEmitter(cast(AsyncEngine, CapturingEngine()), Broadcaster())
    event = await emitter.emit(
        "canary-incident", "telemetry", "thought", {"text": f"The log shows {CANARY} in a debug line"}
    )
    assert CANARY not in json.dumps(event.content)
    assert CANARY not in str(captured[-1]["content"])

    await service.save_postmortem(cast(Any, _Conn()), "canary-incident", f"## Timeline\n\nSaw `{CANARY}`.")
    assert CANARY not in str(captured[-1]["md"])
    assert "## Timeline" in str(captured[-1]["md"])
