"""OpenTelemetry setup (spec section 12): OTLP/HTTP straight to Grafana Cloud, no collector.

- Resource: `service.name`, `service.version` = DEPLOY_SHA, `deployment.environment` = ENV, and
  `service.instance.id` (new per process), so each process exports its own series and a restart
  shows up as a new series (`APP_STARTS_15M` counts them; counters alone cannot show it).
- Traces: `BatchSpanProcessor`; `KeepSampler` keeps every `job.*`, `agent.*`, `llm.*` (and the
  other manual span families) and 20% of plain HTTP request traces.
- Every span of Quill work carries a `service` attribute (`quill-api`, `quill-ops`), because the one
  process reports a single `service.name` for both apps.
- Metrics: `PeriodicExportingMetricReader` every 60 s. Instruments are created in
  `app/common/metrics.py`; only names in its catalogue are exported (allowlist view).
- Logs: structlog lines go through the stdlib logging bridge to `BatchLogRecordProcessor`.
- Auto-instrumentation: FastAPI (spans only; the HTTP histogram is recorded by our middleware so
  it carries the spec's labels), SQLAlchemy, httpx, asyncpg.

With `OTEL_EXPORTER_OTLP_ENDPOINT` unset nothing is exported (local runs, tests).
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Sequence
from typing import Any
from urllib.parse import unquote

from opentelemetry import metrics, trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Span, SpanProcessor
from opentelemetry.sdk.trace.sampling import (
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
    TraceIdRatioBased,
)
from opentelemetry.trace import Link, NonRecordingSpan, SpanContext, SpanKind, TraceFlags
from opentelemetry.util.types import Attributes

from app.common.logging import current_service, set_log_sink
from app.common.settings import ServiceSettings

HTTP_SAMPLE_RATIO = 0.2
METRIC_EXPORT_INTERVAL_MS = 60_000
# Span name prefixes always kept (spec: job.*, agent.*, llm.*; the other manual families are
# kept too so a sampled-out HTTP request never hides an incident's tool calls or actions).
KEEP_PREFIXES = ("job.", "agent.", "llm.", "mcp.tool/", "exec.action/", "rag.", "ingest.")

_configured_service: str | None = None
_providers: list[Any] = []

INSTANCE_ID = uuid.uuid4().hex  # one per process


class KeepSampler(Sampler):
    """Always sample the manual span families; follow the parent otherwise; 20% for new roots."""

    def __init__(self, ratio: float = HTTP_SAMPLE_RATIO) -> None:
        self._default = ParentBased(root=TraceIdRatioBased(ratio))

    def should_sample(
        self,
        parent_context: Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: Any = None,
    ) -> SamplingResult:
        if name.startswith(KEEP_PREFIXES) or name == "chat":
            return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)
        return self._default.should_sample(
            parent_context, trace_id, name, kind, attributes, links, trace_state
        )

    def get_description(self) -> str:
        return "KeepSampler"


class ServiceAttributeProcessor(SpanProcessor):
    """Copies the logical service of the running request or job onto each span."""

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        service = current_service()
        if service is not None:
            span.set_attribute("service", service)


def parse_otlp_headers(raw: str | None) -> dict[str, str]:
    """`OTEL_EXPORTER_OTLP_HEADERS` format: `k=v,k2=v2`, values URL-encoded."""
    headers: dict[str, str] = {}
    for part in (raw or "").split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            headers[key.strip()] = unquote(value.strip())
    return headers


def incident_trace_id(incident_id: str) -> int:
    """The trace ID of an incident's investigation, derived from its ID (spec section 9)."""
    return int.from_bytes(hashlib.sha256(incident_id.encode()).digest()[:16], "big") or 1


def incident_trace_context(incident_id: str) -> Context:
    """A context whose spans join the incident's trace: one trace per incident in Tempo."""
    span_id = int.from_bytes(hashlib.sha256(f"root:{incident_id}".encode()).digest()[:8], "big") or 1
    parent = SpanContext(
        incident_trace_id(incident_id), span_id, is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED)
    )
    return trace.set_span_in_context(NonRecordingSpan(parent))


def setup(service_name: str, settings: ServiceSettings | None = None) -> bool:
    """Configure providers once. Returns True when exporting to Grafana Cloud."""
    global _configured_service
    _configured_service = service_name
    settings = settings or ServiceSettings()
    if not settings.otel_exporter_otlp_endpoint:
        return False
    if _providers:
        return True

    from opentelemetry._logs import set_logger_provider
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    from app.common.metrics import allowlist_views

    endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/")
    secret = settings.otel_exporter_otlp_headers
    headers = parse_otlp_headers(secret.get_secret_value() if secret else None)
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.version": settings.deploy_sha,
            "deployment.environment": settings.env,
            "service.instance.id": INSTANCE_ID,
        }
    )

    tracer_provider = TracerProvider(resource=resource, sampler=KeepSampler())
    tracer_provider.add_span_processor(ServiceAttributeProcessor())
    tracer_provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces", headers=headers))
    )
    trace.set_tracer_provider(tracer_provider)

    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics", headers=headers),
        export_interval_millis=METRIC_EXPORT_INTERVAL_MS,
    )
    meter_provider = MeterProvider(resource=resource, metric_readers=[reader], views=allowlist_views())
    metrics.set_meter_provider(meter_provider)

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=f"{endpoint}/v1/logs", headers=headers))
    )
    set_logger_provider(logger_provider)
    handler = LoggingHandler(level=logging.INFO, logger_provider=logger_provider)
    logging.getLogger().addHandler(handler)  # third-party stdlib loggers
    set_log_sink(handler)  # structlog lines (app events)

    _providers.extend([tracer_provider, meter_provider, logger_provider])
    return True


def instrument_app(app: Any, engine: Any | None) -> None:
    """Auto-instrumentation: FastAPI spans, httpx, asyncpg, and SQLAlchemy when it supports the version.

    The SQLAlchemy instrumentor does not support SQLAlchemy 2.1 yet (it logs an error and does
    nothing), so it is skipped there; asyncpg spans already cover every query.
    """
    from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor  # pyright: ignore[reportMissingTypeStubs]
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.metrics import NoOpMeterProvider

    FastAPIInstrumentor.instrument_app(
        app, meter_provider=NoOpMeterProvider(), excluded_urls="api/health,api/ready"
    )
    HTTPXClientInstrumentor().instrument()
    AsyncPGInstrumentor().instrument()
    import sqlalchemy

    if engine is not None and sqlalchemy.__version__.startswith(("1.", "2.0.")):
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor  # pyright: ignore[reportMissingTypeStubs]

        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)


def shutdown() -> None:
    set_log_sink(None)
    for provider in _providers:
        try:
            provider.shutdown()
        except Exception:  # noqa: S112 - best effort at exit
            continue
    _providers.clear()


def configured_service() -> str | None:
    return _configured_service
