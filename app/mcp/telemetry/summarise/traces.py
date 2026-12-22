# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""Trace summaries (spec section 8, `query_traces` / `get_trace`).

Tempo returns OTLP JSON (`batches` or `resourceSpans`); spans are flattened with their service
name (the span's own `service` attribute when it has one, because one process hosts several
services). The critical path follows, from the root, the child that finishes last; `self_ms` is the
span's duration minus the union of its children's time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

KEEP_ATTRS = (
    "http.route",
    "note",
    "http.response.status_code",
    "http.status_code",
    "db.system",
    "db.operation",
    "gen_ai.request.model",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "prompt_version",
    "cache_hit",
    "top_score",
    "top_k",
    "error.type",
    "exception.type",
    "exception.message",
    "tool",
    "outcome",
)
TOP_SPANS = 5


@dataclass
class Span:
    span_id: str
    parent_id: str | None
    name: str
    service: str
    start_ns: int
    end_ns: int
    error: bool
    attrs: dict[str, Any]
    children: list[Span] = field(default_factory=list)

    @property
    def duration_ms(self) -> float:
        return round((self.end_ns - self.start_ns) / 1e6, 2)

    def brief(self, self_ms: float | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "service": self.service,
            "duration_ms": self.duration_ms,
            "attrs": self.attrs,
        }
        if self_ms is not None:
            out["self_ms"] = round(self_ms, 2)
        return out


def attr_value(v: dict[str, Any]) -> Any:
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in v:
            val = v[key]
            return int(val) if key == "intValue" else val
    return None


def _attrs(raw: list[dict[str, Any]] | None, keep: tuple[str, ...] | None = KEEP_ATTRS) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for a in raw or []:
        k = a.get("key")
        if k and (keep is None or k in keep):
            out[k] = attr_value(a.get("value", {}))
    return out


def _is_error(span: dict[str, Any]) -> bool:
    code = (span.get("status") or {}).get("code")
    return code in (2, "STATUS_CODE_ERROR", "error")


def flatten(trace: dict[str, Any]) -> list[Span]:
    spans: list[Span] = []
    for batch in trace.get("batches") or trace.get("resourceSpans") or []:
        service = str(
            _attrs(batch.get("resource", {}).get("attributes"), ("service.name",)).get(
                "service.name", "unknown"
            )
        )
        for scope in batch.get("scopeSpans") or batch.get("instrumentationLibrarySpans") or []:
            for s in scope.get("spans", []):
                own = _attrs(s.get("attributes"), ("service",)).get("service")
                spans.append(
                    Span(
                        span_id=str(s.get("spanId", "")),
                        parent_id=s.get("parentSpanId") or None,
                        name=str(s.get("name", "")),
                        service=str(own or service),
                        start_ns=int(s.get("startTimeUnixNano", 0)),
                        end_ns=int(s.get("endTimeUnixNano", 0)),
                        error=_is_error(s),
                        attrs=_attrs(s.get("attributes")),
                    )
                )
    return spans


def build_tree(spans: list[Span]) -> Span | None:
    by_id = {s.span_id: s for s in spans}
    roots: list[Span] = []
    for s in spans:
        parent = by_id.get(s.parent_id or "")
        if parent is None:
            roots.append(s)
        else:
            parent.children.append(s)
    if not roots:
        return None
    return max(roots, key=lambda s: s.end_ns - s.start_ns)


def self_time_ms(span: Span) -> float:
    intervals = sorted((max(c.start_ns, span.start_ns), min(c.end_ns, span.end_ns)) for c in span.children)
    covered, cur_s, cur_e = 0, None, None
    for s, e in intervals:
        if e <= s:
            continue
        if cur_e is None or s > cur_e:
            if cur_e is not None and cur_s is not None:
                covered += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None and cur_s is not None:
        covered += cur_e - cur_s
    return max(0.0, (span.end_ns - span.start_ns - covered) / 1e6)


def critical_path(root: Span) -> list[dict[str, Any]]:
    path: list[dict[str, Any]] = []
    node: Span | None = root
    while node is not None and len(path) < 30:
        path.append(node.brief(self_time_ms(node)))
        node = max(node.children, key=lambda c: c.end_ns) if node.children else None
    return path


def summarise_trace(trace: dict[str, Any]) -> dict[str, Any]:
    spans = flatten(trace)
    root = build_tree(spans)
    if root is None:
        return {"critical_path": [], "errors": [], "span_count": 0}
    return {
        "root": root.name,
        "duration_ms": root.duration_ms,
        "span_count": len(spans),
        "critical_path": critical_path(root),
        "errors": [s.brief() for s in spans if s.error][:10],
    }


def trace_brief(trace_id: str, trace: dict[str, Any]) -> dict[str, Any]:
    spans = flatten(trace)
    root = build_tree(spans)
    slowest = sorted(spans, key=lambda s: s.end_ns - s.start_ns, reverse=True)[:TOP_SPANS]
    return {
        "trace_id": trace_id,
        "root": root.name if root else "",
        "duration_ms": root.duration_ms if root else 0,
        "error": any(s.error for s in spans),
        "slowest_spans": [s.brief() for s in slowest],
        "error_spans": [s.brief() for s in spans if s.error][:TOP_SPANS],
    }


def search_brief(hit: dict[str, Any]) -> dict[str, Any]:
    """A trace from Tempo search results (no detail fetch): spans from the matched span sets."""
    spans: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for ss in hit.get("spanSets") or ([hit["spanSet"]] if hit.get("spanSet") else []):
        for s in ss.get("spans", []):
            attrs = _attrs(s.get("attributes"), None)
            brief = {
                "name": s.get("name", ""),
                "service": attrs.pop("service", None)
                or attrs.pop("service.name", hit.get("rootServiceName", "")),
                "duration_ms": round(int(s.get("durationNanos", 0)) / 1e6, 2),
                "attrs": {k: v for k, v in attrs.items() if k in KEEP_ATTRS or k == "status"},
            }
            spans.append(brief)
            if attrs.get("status") == "error":
                errors.append(brief)
    spans.sort(key=lambda b: b["duration_ms"], reverse=True)
    return {
        "trace_id": hit.get("traceID", ""),
        "root": f"{hit.get('rootServiceName', '')}: {hit.get('rootTraceName', '')}",
        "duration_ms": hit.get("durationMs", 0),
        "error": bool(errors),
        "slowest_spans": spans[:TOP_SPANS],
        "error_spans": errors[:TOP_SPANS],
    }
