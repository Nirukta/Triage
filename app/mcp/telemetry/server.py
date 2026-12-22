# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""`mcp-telemetry`: read-only metrics, logs, traces, LLM and quality tools (spec section 8).

One FastMCP server is built per incident (`build_server`) and reached through the in-memory
client, so the incident ID that the spec carries in `X-Incident-Id` is bound at construction.
Every tool goes through `ToolRuntime.run` (caps, redaction, evidence, cache, span, metric).
"""

# No `from __future__ import annotations`: FastMCP reads the real annotations of each tool.

import asyncio
import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.metrics import APP_STARTS_15M
from app.mcp.telemetry.clients.grafana import Loki, Prometheus, Tempo
from app.mcp.telemetry.selectors import log_query, severity_filter, trace_query
from app.mcp.telemetry.summarise import logs as log_sum
from app.mcp.telemetry.summarise import metrics as metric_sum
from app.mcp.telemetry.summarise import traces as trace_sum
from app.mcp.toolkit import (
    MAX_LOG_LINES,
    MAX_SERIES,
    MAX_TRACES,
    Outcome,
    ToolFailure,
    ToolRuntime,
    clip_window,
)

TOOLS = (
    "query_metrics",
    "top_changed_metrics",
    "query_logs",
    "query_traces",
    "get_trace",
    "get_llm_stats",
    "get_quality_signals",
    "get_anomaly_context",
)
BASELINE_LOG_LINES = 100  # part of the 500-line budget, used to prime templates
INCIDENT_LOG_LINES = MAX_LOG_LINES - BASELINE_LOG_LINES
TRACE_DETAILS = 5

H = "http_server_request_duration_seconds"
# The fixed catalogue `top_changed_metrics` evaluates ({svc} = service label).
CATALOGUE: dict[str, str] = {
    "request_rate": f'sum(rate({H}_count{{service="{{svc}}"}}[5m]))',
    "error_ratio": (
        f'sum(rate({H}_count{{service="{{svc}}",http_response_status_code=~"5.."}}[5m])) '
        f'/ sum(rate({H}_count{{service="{{svc}}"}}[5m]))'
    ),
    "p95_latency_by_route": f'histogram_quantile(0.95, sum by (le, http_route) (rate({H}_bucket{{service="{{svc}}"}}[5m])))',
    "llm_requests_by_outcome": "sum by (outcome) (rate(quill_llm_requests_total[5m]))",
    "llm_tokens_per_request": (
        'sum by (feature) (rate(quill_llm_tokens_total{direction="in"}[5m])) '
        "/ sum by (feature) (rate(quill_llm_requests_total[5m]))"
    ),
    "llm_latency_p95_by_model": "histogram_quantile(0.95, sum by (le, model) (rate(quill_llm_latency_seconds_bucket[5m])))",
    "llm_ttft_p95": "histogram_quantile(0.95, sum by (le) (rate(quill_llm_ttft_seconds_bucket[5m])))",
    "llm_cost_per_min": "sum by (model) (rate(quill_llm_cost_usd_total[5m])) * 60",
    "embed_requests_by_outcome": "sum by (outcome) (rate(quill_embed_requests_total[5m]))",
    "retrieval_top_score_p50": "histogram_quantile(0.5, sum by (le) (rate(quill_retrieval_top_score_bucket[15m])))",
    "groundedness_p50": "histogram_quantile(0.5, sum by (le) (rate(quill_groundedness_score_bucket[30m])))",
    "cache_hit_ratio": (
        'sum(rate(quill_cache_requests_total{result="hit"}[5m])) / sum(rate(quill_cache_requests_total[5m]))'
    ),
    "not_found_ratio": 'sum(rate(quill_answers_total{not_found="true"}[5m])) / sum(rate(quill_answers_total[5m]))',
    "thumbs_down_ratio": (
        'sum(rate(quill_feedback_total{rating="down"}[15m])) / sum(rate(quill_feedback_total[15m]))'
    ),
    "queue_depth": "max by (queue) (quill_queue_depth)",
    "oldest_job_age_s": "max by (queue) (quill_queue_oldest_job_age_seconds)",
    "db_pool_in_use": "max(quill_db_pool_in_use)",
    "db_pool_wait_p95": "histogram_quantile(0.95, sum by (le) (rate(quill_db_pool_wait_seconds_bucket[5m])))",
    "process_memory_mb": "max(process_memory_bytes) / 1048576",
    "app_starts_15m": f"{APP_STARTS_15M} or vector(0)",
}


@dataclass(frozen=True)
class TelemetryDeps:
    engine: AsyncEngine
    prometheus: Prometheus
    loki: Loki
    tempo: Tempo
    templates: log_sum.TemplateStore


def _window_s(start: datetime, end: datetime) -> int:
    return max(60, int((end - start).total_seconds()))


def _finite(v: float) -> float | None:
    return round(v, 6) if math.isfinite(v) else None


def build_server(deps: TelemetryDeps, rt: ToolRuntime) -> FastMCP:
    mcp = FastMCP("mcp-telemetry")

    async def _metrics(
        promql: str, start: datetime, end: datetime, step_s: int, notes: list[str]
    ) -> tuple[list[dict[str, Any]], bool, tuple[datetime, datetime]]:
        s, e = clip_window(start, end, notes)
        length = e - s
        inc, base = await asyncio.gather(
            deps.prometheus.query_range(promql, s, e, step_s),
            deps.prometheus.query_range(promql, s - length, s, step_s),
        )
        truncated = len(inc) > MAX_SERIES
        if truncated:
            notes.append(f"{len(inc)} series matched; kept the first {MAX_SERIES}")
        return metric_sum.summarise_matrix(inc[:MAX_SERIES], base), truncated, (s, e)

    @mcp.tool()
    async def query_metrics(promql: str, start: datetime, end: datetime, step_s: int = 60) -> dict[str, Any]:
        """Run a PromQL range query and summarise each series against the window just before it.

        Use when you have a specific metric hypothesis (error ratio, latency, tokens, pool usage).
        Do not use for a first broad look (use top_changed_metrics) or for logs and traces.
        Example: query_metrics(promql='sum(rate(quill_llm_requests_total{outcome="rate_limited"}[5m]))',
        start="2026-01-01T10:00:00Z", end="2026-01-01T10:30:00Z")
        """

        async def body(notes: list[str]) -> Outcome:
            series, truncated, window = await _metrics(promql, start, end, step_s, notes)
            if not series:
                raise ToolFailure("not_found", "no series matched; check metric and label names")
            top = max(series, key=metric_sum.change_magnitude)
            return Outcome(
                summary={"series": series},
                full={"series": series},
                finding=f"{len(series)} series; largest change ratio {top['change_ratio']} ({top['labels']})",
                truncated=truncated,
                window=window,
                query=promql,
            )

        return await rt.run(
            "query_metrics", "metrics", {"promql": promql, "start": start, "end": end, "step_s": step_s}, body
        )

    @mcp.tool()
    async def top_changed_metrics(
        service: str, start: datetime, end: datetime, limit: int = 10
    ) -> dict[str, Any]:
        """Rank a fixed catalogue of Quill metrics by how much they moved versus the prior window.

        Use first, to see which signals shifted (errors, latency, LLM, cache, queue, DB pool, memory).
        Do not use to test a precise hypothesis; follow up with query_metrics for that.
        Example: top_changed_metrics(service="quill-api", start="2026-01-01T10:00:00Z",
        end="2026-01-01T10:30:00Z", limit=10)
        """

        async def body(notes: list[str]) -> Outcome:
            s, e = clip_window(start, end, notes)
            step = max(60, _window_s(s, e) // 60)
            names = list(CATALOGUE)
            results = await asyncio.gather(
                *[_metrics(CATALOGUE[n].replace("{svc}", service), s, e, step, []) for n in names],
                return_exceptions=True,
            )
            ranked: list[dict[str, Any]] = []
            failed: list[str] = []
            for name, res in zip(names, results, strict=True):
                if isinstance(res, BaseException):
                    failed.append(name)
                    continue
                for series in res[0]:
                    ranked.append({"metric": name, **series})
            if failed:
                notes.append(f"{len(failed)} catalogue queries failed: {', '.join(failed[:5])}")
            if not ranked:
                raise ToolFailure("not_found", f"no catalogue metric has data for service {service!r}")
            ranked.sort(key=metric_sum.change_magnitude, reverse=True)
            top = ranked[: max(1, min(limit, MAX_SERIES))]
            return Outcome(
                summary={"series": top},
                full={"series": ranked},
                finding="most changed: " + ", ".join(f"{r['metric']} x{r['change_ratio']}" for r in top[:3]),
                window=(s, e),
                query=f"catalogue({service})",
            )

        return await rt.run(
            "top_changed_metrics",
            "metrics",
            {"service": service, "start": start, "end": end, "limit": limit},
            body,
        )

    @mcp.tool()
    async def query_logs(
        service: str, logql: str | None, start: datetime, end: datetime, level: str | None = None
    ) -> dict[str, Any]:
        """Summarise logs into Drain3 templates with counts, first-seen times and whether each is new.

        Use to find new or surging error messages and their exact text. Do not use for numeric
        trends (use metrics) or request timing (use traces). logql may be null for all the
        service's logs, or a full LogQL query such as
        {service_name=~".+"} | service="quill-api" | event="llm_rate_limited".
        level is the lowest severity to include: "warning" (warnings and errors; provider refusals
        and slow queries are warnings), "error", or null for every line.
        Example: query_logs(service="quill-api", logql=null, start="2026-01-01T10:00:00Z",
        end="2026-01-01T10:30:00Z", level="warning")
        """

        async def body(notes: list[str]) -> Outcome:
            s, e = clip_window(start, end, notes)
            base_query = log_query(service, logql)
            severity = severity_filter(level)
            query = base_query + severity
            inc_lines = await deps.loki.query_range(query, s, e, INCIDENT_LOG_LINES)
            if not inc_lines and severity and severity != severity_filter("warning"):
                query = base_query + severity_filter("warning")
                inc_lines = await deps.loki.query_range(query, s, e, INCIDENT_LOG_LINES)
                if inc_lines:
                    notes.append("no error lines matched, so these are the warnings")
            if not inc_lines:
                notes.append("no lines matched; level=null returns every line of the service")
            base_lines = await deps.loki.query_range(query, s - (e - s), s, BASELINE_LOG_LINES)
            truncated = len(inc_lines) >= INCIDENT_LOG_LINES
            if truncated:
                notes.append(f"only the newest {INCIDENT_LOG_LINES} lines were fetched")
            state = await deps.templates.load(service)
            log_sum.learn(state, base_lines)
            summary = log_sum.summarise_logs(state, inc_lines, s)
            await deps.templates.save(service, state)
            new = [t for t in summary["templates"] if t["is_new_since_start"]]
            return Outcome(
                summary=summary,
                full={"summary": summary, "lines": [line for _, line, _ in inc_lines]},
                finding=(
                    f"{summary['total_lines']} lines, {summary['level_counts'].get('error', 0)} errors, "
                    f"{len(new)} new templates" + (f"; top new: {new[0]['template'][:120]}" if new else "")
                ),
                truncated=truncated,
                window=(s, e),
                query=query,
            )

        return await rt.run(
            "query_logs",
            "logs",
            {"service": service, "logql": logql, "start": start, "end": end, "level": level},
            body,
        )

    @mcp.tool()
    async def query_traces(traceql: str, start: datetime, end: datetime, limit: int = 20) -> dict[str, Any]:
        """Search traces with TraceQL and summarise the slowest and erroring spans of each match.

        Use to see where time goes or which span fails (DB, retrieval, LLM). Do not use for
        rates or ratios (use metrics). The 5 slowest matches are fetched in full.
        Useful filters: name = "chat" (one answer), name = "llm.generate", span.service = "quill-api",
        span.http.route, status = error, duration.
        Example: query_traces(traceql='{ span.service = "quill-api" && duration > 2s }',
        start="2026-01-01T10:00:00Z", end="2026-01-01T10:30:00Z", limit=10)
        """

        async def body(notes: list[str]) -> Outcome:
            s, e = clip_window(start, end, notes)
            n = max(1, min(limit, MAX_TRACES))
            query = trace_query(traceql)
            hits = await deps.tempo.search(query, s, e, n)
            if not hits:
                raise ToolFailure("not_found", "no traces matched; widen the window or relax the TraceQL")
            hits.sort(key=lambda h: int(h.get("durationMs", 0) or 0), reverse=True)
            detail_ids = [str(h.get("traceID")) for h in hits[:TRACE_DETAILS]]
            fetched = await asyncio.gather(*[deps.tempo.trace(t) for t in detail_ids], return_exceptions=True)
            details = {t: d for t, d in zip(detail_ids, fetched, strict=True) if isinstance(d, dict)}
            briefs = [
                trace_sum.trace_brief(str(h.get("traceID")), details[str(h.get("traceID"))])
                if str(h.get("traceID")) in details
                else trace_sum.search_brief(h)
                for h in hits
            ]
            summary = {"matched": len(hits), "traces": briefs}
            errors = sum(1 for b in briefs if b["error"])
            return Outcome(
                summary=summary,
                full=summary,
                finding=f"{len(hits)} traces, {errors} with errors; slowest {briefs[0]['duration_ms']} ms ({briefs[0]['root']})",
                truncated=len(hits) >= n,
                window=(s, e),
                query=query,
            )

        return await rt.run(
            "query_traces", "traces", {"traceql": traceql, "start": start, "end": end, "limit": limit}, body
        )

    @mcp.tool()
    async def get_trace(trace_id: str) -> dict[str, Any]:
        """Fetch one trace and return its critical path (with self time per span) and its errors.

        Use after query_traces to explain one slow or failed request. Do not use to search.
        Example: get_trace(trace_id="4bf92f3577b34da6a3ce929d0e0e4736")
        """

        async def body(notes: list[str]) -> Outcome:
            tid = trace_id.strip().lower()
            if not tid or len(tid) > 32 or any(c not in "0123456789abcdef" for c in tid):
                raise ToolFailure("bad_query", "trace_id must be up to 32 hex characters")
            summary = trace_sum.summarise_trace(await deps.tempo.trace(tid))
            if not summary["critical_path"]:
                raise ToolFailure("not_found", "trace has no spans (not ingested yet, or expired)")
            heaviest = max(summary["critical_path"], key=lambda sp: sp.get("self_ms", 0))
            return Outcome(
                summary=summary,
                full=summary,
                finding=f"{summary['duration_ms']} ms; most self time in {heaviest['name']} ({heaviest['self_ms']} ms); {len(summary['errors'])} error spans",
                query=tid,
            )

        return await rt.run("get_trace", "traces", {"trace_id": trace_id}, body)

    async def _instant(promql: str, at: datetime) -> list[tuple[dict[str, str], float]]:
        try:
            return await deps.prometheus.query(promql, at)
        except ToolFailure:
            return []

    async def _llm_window(group: str, end: datetime, w: int) -> dict[str, dict[str, Any]]:
        by = f"sum by ({group})"
        rng = f"[{w}s]"
        queries = {
            "calls": f"{by} (increase(quill_llm_requests_total{rng}))",
            "errors": f'{by} (increase(quill_llm_requests_total{{outcome!="ok"}}{rng}))',
            "tokens_in": f'{by} (increase(quill_llm_tokens_total{{direction="in"}}{rng}))',
            "tokens_out": f'{by} (increase(quill_llm_tokens_total{{direction="out"}}{rng}))',
            "cost_usd": f"{by} (increase(quill_llm_cost_usd_total{rng}))",
            "latency_p50_ms": f"histogram_quantile(0.5, sum by (le, {group}) (increase(quill_llm_latency_seconds_bucket{rng}))) * 1000",
            "latency_p95_ms": f"histogram_quantile(0.95, sum by (le, {group}) (increase(quill_llm_latency_seconds_bucket{rng}))) * 1000",
        }
        if group == "model":
            queries["ttft_p95_ms"] = (
                f"histogram_quantile(0.95, sum by (le, model) (increase(quill_llm_ttft_seconds_bucket{rng}))) * 1000"
            )
        codes_q = f"sum by ({group}, outcome) (increase(quill_llm_requests_total{rng}))"
        names = list(queries)
        results = await asyncio.gather(*[_instant(queries[n], end) for n in names], _instant(codes_q, end))
        groups: dict[str, dict[str, Any]] = {}
        for name, rows in zip(names, results[:-1], strict=True):
            for labels, value in rows:
                groups.setdefault(labels.get(group, "unknown"), {})[name] = _finite(value)
        for labels, value in results[-1]:
            g = groups.setdefault(labels.get(group, "unknown"), {})
            if labels.get("outcome", "ok") != "ok" and value > 0:
                g.setdefault("error_codes", {})[labels.get("outcome", "error")] = round(value)
        for g in groups.values():
            calls = g.get("calls") or 0
            tin, tout = g.pop("tokens_in", 0) or 0, g.pop("tokens_out", 0) or 0
            g["tokens_in_avg"] = round(tin / calls, 1) if calls else None
            g["tokens_out_avg"] = round(tout / calls, 1) if calls else None
            g.setdefault("error_codes", {})
        return groups

    @mcp.tool()
    async def get_llm_stats(
        start: datetime, end: datetime, group_by: Literal["model", "prompt_version", "route"] = "model"
    ) -> dict[str, Any]:
        """Compare LLM calls, errors, tokens, cost and latency per group with the prior window.

        Use for rate limiting, token or cost spikes, prompt-version changes and slow models.
        Do not use for retrieval or answer quality (use get_quality_signals).
        group_by "route" groups by the feature that made the call (chat, summary, judge).
        Example: get_llm_stats(start="2026-01-01T10:00:00Z", end="2026-01-01T10:30:00Z", group_by="prompt_version")
        """

        async def body(notes: list[str]) -> Outcome:
            s, e = clip_window(start, end, notes)
            label = "feature" if group_by == "route" else group_by
            w = _window_s(s, e)
            inc, base = await asyncio.gather(_llm_window(label, e, w), _llm_window(label, s, w))
            if not inc and not base:
                raise ToolFailure("not_found", "no LLM metrics in this window")
            groups = [
                {"key": k, **v} for k, v in sorted(inc.items(), key=lambda kv: -(kv[1].get("calls") or 0))
            ]
            baseline = [{"key": k, **v} for k, v in sorted(base.items())]
            top = groups[0] if groups else {"key": "none"}
            return Outcome(
                summary={"groups": groups, "baseline": baseline},
                full={"groups": groups, "baseline": baseline},
                finding=f"{len(groups)} {group_by} groups; busiest {top['key']}: calls={top.get('calls')}, errors={top.get('errors')}, tokens_in_avg={top.get('tokens_in_avg')}",
                window=(s, e),
                query=f"llm_stats by {label}",
            )

        return await rt.run(
            "get_llm_stats", "metrics", {"start": start, "end": end, "group_by": group_by}, body
        )

    @mcp.tool()
    async def get_quality_signals(start: datetime, end: datetime) -> dict[str, Any]:
        """Compare RAG answer-quality signals between the incident and the prior window.

        Use when answers may have got worse without errors: retrieval score, groundedness,
        thumbs-down, not-found and cache-hit ratios. Do not use for latency or error rates.
        Example: get_quality_signals(start="2026-01-01T10:00:00Z", end="2026-01-01T10:30:00Z")
        """

        async def body(notes: list[str]) -> Outcome:
            s, e = clip_window(start, end, notes)
            w = f"[{_window_s(s, e)}s]"
            q = {
                "retrieval_top_score": f"histogram_quantile(0.5, sum by (le) (increase(quill_retrieval_top_score_bucket{w})))",
                "groundedness": f"histogram_quantile(0.5, sum by (le) (increase(quill_groundedness_score_bucket{w})))",
                "thumbs_down_ratio": f'sum(increase(quill_feedback_total{{rating="down"}}{w})) / sum(increase(quill_feedback_total{w}))',
                "not_found_ratio": f'sum(increase(quill_answers_total{{not_found="true"}}{w})) / sum(increase(quill_answers_total{w}))',
                "cache_hit_ratio": f'sum(increase(quill_cache_requests_total{{result="hit"}}{w})) / sum(increase(quill_cache_requests_total{w}))',
            }
            names = list(q)
            inc = await asyncio.gather(*[_instant(q[n], e) for n in names])
            base = await asyncio.gather(*[_instant(q[n], s) for n in names])
            summary: dict[str, Any] = {}
            for n, i_rows, b_rows in zip(names, inc, base, strict=True):
                summary[n] = {
                    "baseline": _finite(b_rows[0][1]) if b_rows else None,
                    "incident": _finite(i_rows[0][1]) if i_rows else None,
                }
            if all(v["incident"] is None for v in summary.values()):
                raise ToolFailure("not_found", "no quality metrics in this window")
            moved = [
                n
                for n, v in summary.items()
                if v["baseline"]
                and v["incident"] is not None
                and abs(v["incident"] - v["baseline"]) > 0.1 * abs(v["baseline"])
            ]
            return Outcome(
                summary=summary,
                full=summary,
                finding="moved >10%: " + (", ".join(moved) if moved else "none"),
                window=(s, e),
                query="quality_signals",
            )

        return await rt.run("get_quality_signals", "metrics", {"start": start, "end": end}, body)

    @mcp.tool()
    async def get_anomaly_context(incident_id: str) -> dict[str, Any]:
        """Return the anomaly detector's ranked shifted signals for this incident.

        Use at the start when the incident came from the anomaly detector, to see which signals
        moved and when. Do not use for Grafana-alert incidents (it returns not_found).
        Example: get_anomaly_context(incident_id="<the incident id from the brief>")
        """

        async def body(notes: list[str]) -> Outcome:
            if incident_id.strip() != rt.incident_id:
                raise ToolFailure("not_found", "only the current incident's anomaly context is available")
            async with deps.engine.connect() as conn:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT payload, starts_at FROM triage.alerts WHERE incident_id = :i AND source = 'anomaly' "
                            "ORDER BY starts_at"
                        ),
                        {"i": rt.incident_id},
                    )
                ).all()
            if not rows:
                raise ToolFailure("not_found", "this incident has no anomaly-detector alerts")
            payload = rows[0][0] if isinstance(rows[0][0], dict) else json.loads(rows[0][0])
            signals = sorted(
                payload.get("signals", []), key=lambda sg: abs(float(sg.get("z", 0))), reverse=True
            )
            summary = {
                "detector_version": payload.get("detector_version"),
                "if_score": payload.get("if_score"),
                "signals": signals,
            }
            return Outcome(
                summary=summary,
                full={"alerts": [r[0] for r in rows]},
                finding="top signals: "
                + ", ".join(f"{sg.get('name')} z={sg.get('z')}" for sg in signals[:3]),
                query=incident_id,
            )

        return await rt.run("get_anomaly_context", "anomaly", {"incident_id": incident_id}, body)

    return mcp
