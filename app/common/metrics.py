"""The metric catalogue (spec section 12), created in one place.

Instrument names are chosen so that Grafana Cloud's OTLP-to-Prometheus translation produces the
spec's names exactly: counters gain `_total`, a unit of `s` adds `_seconds` and `By` adds
`_bytes`. `prometheus_name()` implements the same rule and a test compares the result with the
spec's list.

Forbidden labels anywhere: user IDs, document IDs, conversation IDs, raw paths, trace IDs.
`attrs()` drops them before any measurement is recorded.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from opentelemetry import metrics
from opentelemetry.metrics import CallbackOptions, Observation

Kind = Literal["counter", "histogram", "gauge", "updown"]

FORBIDDEN_LABELS = frozenset(
    {"user_id", "document_id", "conversation_id", "message_id", "path", "url", "trace_id", "span_id"}
)

RETRIEVAL_SCORE_BUCKETS = [round(0.1 + 0.05 * i, 2) for i in range(19)]  # 0.10 .. 1.00
LATENCY_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 7.5, 10, 15, 30, 60]


@dataclass(frozen=True)
class MetricDef:
    name: str  # OTel instrument name
    kind: Kind
    unit: str
    description: str
    buckets: tuple[float, ...] | None = None


# App processes started in the last 15 minutes: `app_starts_total` series (one per process, see
# `service.instance.id` in telemetry.py) seen in the last 15 min but not 15 min ago. Used by the
# ServiceRestarts alert and the telemetry MCP server.
APP_STARTS_15M = (
    "count(max_over_time(app_starts_total[15m]) unless max_over_time(app_starts_total[2m] offset 15m))"
)


def prometheus_name(d: MetricDef) -> str:
    """The name Prometheus shows for an OTLP metric (Grafana Cloud's default translation)."""
    name = d.name
    suffix = {"s": "_seconds", "By": "_bytes"}.get(d.unit, "")
    if suffix and not name.endswith(suffix):
        name += suffix
    if d.kind == "counter" and not name.endswith("_total"):
        name += "_total"
    return name


CATALOGUE: tuple[MetricDef, ...] = (
    MetricDef(
        "http_server_request_duration", "histogram", "s", "HTTP server latency", tuple(LATENCY_BUCKETS)
    ),
    MetricDef("quill_llm_requests", "counter", "", "LLM provider requests by outcome"),
    MetricDef("quill_llm_tokens", "counter", "", "LLM tokens by direction"),
    MetricDef("quill_llm_cost_usd", "counter", "", "Notional LLM cost from list prices"),
    MetricDef("quill_llm_latency", "histogram", "s", "LLM call latency", tuple(LATENCY_BUCKETS)),
    MetricDef("quill_llm_ttft", "histogram", "s", "Chat time to first token", tuple(LATENCY_BUCKETS)),
    MetricDef("quill_embed_requests", "counter", "", "Embedding requests by outcome"),
    MetricDef(
        "quill_retrieval_top_score", "histogram", "", "Top retrieval score", tuple(RETRIEVAL_SCORE_BUCKETS)
    ),
    MetricDef("quill_answers", "counter", "", "Answers by not_found and cache_hit"),
    MetricDef("quill_feedback", "counter", "", "Feedback by rating"),
    MetricDef(
        "quill_groundedness_score", "histogram", "", "Sampled groundedness", tuple(RETRIEVAL_SCORE_BUCKETS)
    ),
    MetricDef("quill_cache_requests", "counter", "", "Answer cache lookups"),
    MetricDef("quill_queue_depth", "gauge", "", "Queued jobs per queue"),
    MetricDef("quill_queue_oldest_job_age", "gauge", "s", "Age of the oldest queued job"),
    MetricDef("quill_db_pool_in_use", "gauge", "", "Checked-out DB connections"),
    MetricDef("quill_db_pool_overflow", "gauge", "", "DB overflow connections in use"),
    MetricDef("quill_db_pool_wait", "histogram", "s", "Wait for a DB connection", tuple(LATENCY_BUCKETS)),
    MetricDef("quill_documents_by_status", "gauge", "", "Documents per status"),
    MetricDef("triage_incidents", "counter", "", "Incidents opened"),
    MetricDef("triage_diagnosis", "histogram", "s", "Time to diagnosis", (30, 60, 120, 240, 480, 900, 1800)),
    MetricDef(
        "triage_incident_tokens",
        "histogram",
        "",
        "Tokens per incident",
        (5e3, 1e4, 2.5e4, 5e4, 1e5, 1.5e5, 3e5),
    ),
    MetricDef(
        "triage_incident_cost_usd",
        "histogram",
        "",
        "Notional cost per incident",
        (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2),
    ),
    MetricDef("triage_tool_calls", "counter", "", "MCP tool calls"),
    MetricDef("triage_actions", "counter", "", "Executor actions"),
    MetricDef("triage_alert_poll_errors", "counter", "", "Grafana alert poll failures"),
    MetricDef("anomaly_score", "gauge", "", "Detector score per signal"),
    MetricDef("process_memory", "gauge", "By", "Resident memory of the app process"),
    MetricDef("process_cpu_time", "gauge", "s", "CPU time used by the app process"),
    MetricDef("app_starts", "counter", "", "App process starts (boot records)"),
    MetricDef("dependency_up", "gauge", "", "1 when a dependency answered its last probe"),
)

BY_NAME = {d.name: d for d in CATALOGUE}


def allowlist_views() -> list[Any]:
    """Views that keep catalogue metrics (with their buckets) and drop everything else."""
    from opentelemetry.sdk.metrics.view import DropAggregation, ExplicitBucketHistogramAggregation, View

    views: list[Any] = []
    for d in CATALOGUE:
        if d.kind == "histogram" and d.buckets:
            views.append(
                View(
                    instrument_name=d.name,
                    aggregation=ExplicitBucketHistogramAggregation(boundaries=list(d.buckets)),
                )
            )
        else:
            views.append(View(instrument_name=d.name))
    views.append(View(instrument_name="*", aggregation=DropAggregation()))
    return views


def attrs(values: Mapping[str, Any]) -> dict[str, str | int | float | bool]:
    """Measurement attributes with forbidden labels removed and values made scalar."""
    out: dict[str, str | int | float | bool] = {}
    for key, value in values.items():
        if key in FORBIDDEN_LABELS or value is None:
            continue
        out[key] = value if isinstance(value, str | int | float | bool) else str(value)
    return out


class Metrics:
    """Lazily-created instruments on the global meter provider (no-op until telemetry.setup)."""

    def __init__(self) -> None:
        self._instruments: dict[str, Any] = {}
        self._gauge_values: dict[str, dict[tuple[tuple[str, Any], ...], float]] = {}

    def _meter(self) -> metrics.Meter:
        return metrics.get_meter("app")

    def _get(self, name: str) -> Any:
        if name in self._instruments:
            return self._instruments[name]
        d = BY_NAME[name]
        meter = self._meter()
        if d.kind == "counter":
            inst: Any = meter.create_counter(d.name, unit=d.unit, description=d.description)
        elif d.kind == "histogram":
            inst = meter.create_histogram(d.name, unit=d.unit, description=d.description)
        elif d.kind == "updown":
            inst = meter.create_up_down_counter(d.name, unit=d.unit, description=d.description)
        else:
            self._gauge_values.setdefault(name, {})
            inst = meter.create_observable_gauge(
                d.name, callbacks=[self._gauge_callback(name)], unit=d.unit, description=d.description
            )
        self._instruments[name] = inst
        return inst

    def _gauge_callback(self, name: str) -> Callable[[CallbackOptions], Iterable[Observation]]:
        def callback(_options: CallbackOptions) -> Iterable[Observation]:
            for key, value in list(self._gauge_values.get(name, {}).items()):
                yield Observation(value, dict(key))

        return callback

    def add(self, metric: str, value: float = 1, /, **labels: Any) -> None:
        self._get(metric).add(value, attrs(labels))

    def record(self, metric: str, value: float, /, **labels: Any) -> None:
        self._get(metric).record(value, attrs(labels))

    def set(self, metric: str, value: float, /, **labels: Any) -> None:
        """Set a gauge's current value for a label set (exported at the next collection)."""
        self._get(metric)
        key = tuple(sorted(attrs(labels).items()))
        self._gauge_values[metric][key] = float(value)

    def reset(self) -> None:
        """Forget instruments (tests swap the meter provider)."""
        self._instruments.clear()
        self._gauge_values.clear()


METRICS = Metrics()
