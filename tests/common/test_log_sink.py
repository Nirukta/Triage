"""structlog lines carry the module's logical service and reach the OTel sink with attributes."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.common.http_metrics import http_metrics_middleware
from app.common.logging import (
    configure_logging,
    current_service,
    get_logger,
    service_for_module,
    service_scope,
    set_log_sink,
)
from app.common.telemetry import ServiceAttributeProcessor


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_service_mapping() -> None:
    assert service_for_module("app.quill.chat", "x") == "quill-api"
    assert service_for_module("app.quill_ops.store", "x") == "quill-ops"
    assert service_for_module("app.triage.detector.score", "x") == "anomaly-detector"
    assert service_for_module("app.mcp.toolkit", "x") == "triage"
    assert service_for_module("app.common.db", "triage") == "triage"


async def test_shared_modules_log_under_the_service_they_work_for() -> None:
    async def inner() -> str:
        return service_for_module("app.common.llm", "triage")

    with service_scope("quill-api"):
        assert await asyncio.create_task(inner()) == "quill-api"  # tasks inherit it
        assert service_for_module("app.triage.worker", "x") == "triage"  # an app module keeps its own
        with service_scope(None):
            assert current_service() == "quill-api"
    assert await inner() == "triage"


def test_requests_and_spans_carry_the_quill_service(capsys: pytest.CaptureFixture[str]) -> None:
    """A streamed answer logs its provider calls after the middleware returned."""
    configure_logging("triage", deploy_sha="abc")
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(ServiceAttributeProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("t")
    app = FastAPI()
    app.middleware("http")(http_metrics_middleware)

    async def stream() -> AsyncIterator[str]:
        for i in range(2):
            await asyncio.sleep(0)
            with tracer.start_as_current_span("llm.generate"):
                get_logger("app.common.llm").warning("llm_rate_limited", attempt=i)
            yield "x"

    async def answer() -> StreamingResponse:
        return StreamingResponse(stream())

    app.add_api_route("/quill/api/messages", answer)
    app.add_api_route("/api/incidents", answer)
    client = TestClient(app)
    for path, service in (("/quill/api/messages", "quill-api"), ("/api/incidents", "triage")):
        exporter.clear()
        assert client.get(path).text == "xx"
        lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if "llm_rate_limited" in x]
        assert [x["service"] for x in lines] == [service, service]
        expected = service if service != "triage" else None
        assert [(s.attributes or {}).get("service") for s in exporter.get_finished_spans()] == [expected] * 2


def test_lines_reach_sink_with_attributes(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("triage", deploy_sha="abc")
    sink = Capture()
    set_log_sink(sink)
    try:
        get_logger("app.quill.chat").warning("llm_rate_limited", model="m", password="x")
        get_logger("app.common.db").debug("ignored_below_sink_level")
    finally:
        set_log_sink(None)
    line = json.loads(capsys.readouterr().out.strip().splitlines()[0])
    assert line["service"] == "quill-api" and line["event"] == "llm_rate_limited"
    assert line["password"] == "[REDACTED:password]"
    [record] = sink.records
    assert record.levelno == logging.WARNING
    assert getattr(record, "service") == "quill-api"  # noqa: B009 - set by the log bridge
    assert getattr(record, "event") == "llm_rate_limited"  # noqa: B009
    assert json.loads(record.getMessage())["model"] == "m"
