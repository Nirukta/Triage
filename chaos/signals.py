"""Expected symptoms (spec section 11, last column) as PromQL, and the check that waits for them.

Where the spec names a span (`rag.retrieve`) or a database metric the free stack does not have
(DB CPU), the nearest catalogue metric stands in: chat p95 for retrieval time, pool waits for
database load.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Protocol

from chaos.models import SignalExpectation

H = "http_server_request_duration_seconds"
Q = 'service="quill-api"'
CHAT = 'http_route=~".*/messages"'
OTHER = 'http_route!~".*/messages"'


def _s(
    name: str, promql: str, direction: str, *, ratio: float | None = None, threshold: float | None = None
) -> SignalExpectation:
    return SignalExpectation(
        name=name,
        promql=promql,
        direction="up" if direction == "up" else "down",
        min_ratio=ratio,
        threshold=threshold,
    )


SIGNALS: dict[str, SignalExpectation] = {
    s.name: s
    for s in (
        _s(
            "chat_5xx_ratio",
            f'sum(rate({H}_count{{{Q},{CHAT},http_response_status_code=~"5.."}}[2m])) '
            f"/ sum(rate({H}_count{{{Q},{CHAT}}}[2m]))",
            "up",
            threshold=0.2,
        ),
        _s(
            "chat_p95",
            f"histogram_quantile(0.95, sum by (le) (rate({H}_bucket{{{Q},{CHAT}}}[5m])))",
            "up",
            ratio=1.5,
        ),
        _s(
            "other_p95",
            f"histogram_quantile(0.95, sum by (le) (rate({H}_bucket{{{Q},{OTHER}}}[5m])))",
            "up",
            ratio=1.5,
        ),
        _s(
            "db_pool_wait_p95",
            "histogram_quantile(0.95, sum by (le) (rate(quill_db_pool_wait_seconds_bucket[5m])))",
            "up",
            threshold=0.05,
        ),
        _s("oldest_job_age", 'max(quill_queue_oldest_job_age_seconds{queue="quill"})', "up", threshold=300),
        _s("queue_depth", 'max(quill_queue_depth{queue="quill"})', "up", ratio=3, threshold=10),
        _s("process_memory", "max(process_memory_bytes)", "up", ratio=1.3, threshold=420 * 2**20),
        _s("fallback_up", 'min(dependency_up{name="fallback"})', "down", threshold=0.5),
        _s("cpu", "sum(rate(process_cpu_time_seconds[5m]))", "up", ratio=2),
        _s(
            "llm_429_ratio",
            'sum(rate(quill_llm_requests_total{outcome="rate_limited"}[5m])) / sum(rate(quill_llm_requests_total[5m]))',
            "up",
            threshold=0.3,
        ),
        _s(
            "ttft_p95",
            "histogram_quantile(0.95, sum by (le) (rate(quill_llm_ttft_seconds_bucket[5m])))",
            "up",
            threshold=6,
        ),
        _s(
            "tokens_per_request",
            'sum(rate(quill_llm_tokens_total{feature="chat",direction="in"}[5m])) '
            '/ sum(rate(quill_llm_requests_total{feature="chat"}[5m]))',
            "up",
            ratio=2.5,
        ),
        _s("cost_per_min", "sum(rate(quill_llm_cost_usd_total[5m])) * 60", "up", ratio=1.5),
        _s(
            "retrieval_top_score_p50",
            "histogram_quantile(0.5, sum by (le) (rate(quill_retrieval_top_score_bucket[10m])))",
            "down",
            ratio=1.2,
        ),
        _s(
            "not_found_ratio",
            'sum(rate(quill_answers_total{not_found="true"}[10m])) / sum(rate(quill_answers_total[10m]))',
            "up",
            ratio=1.5,
        ),
        _s(
            "thumbs_down_ratio",
            'sum(rate(quill_feedback_total{rating="down"}[10m])) / sum(rate(quill_feedback_total[10m]))',
            "up",
            ratio=1.5,
        ),
        _s(
            "cache_hit_ratio",
            'sum(rate(quill_cache_requests_total{result="hit"}[10m])) / sum(rate(quill_cache_requests_total[10m]))',
            "up",
            ratio=1.5,
        ),
        _s(
            "groundedness_p50",
            "histogram_quantile(0.5, sum by (le) (rate(quill_groundedness_score_bucket[30m])))",
            "down",
            ratio=1.2,
        ),
    )
}


class Querier(Protocol):
    """What `check` needs from `ChaosContext` (kept small for tests)."""

    async def query(self, promql: str, at: datetime | None = None) -> float | None: ...


async def check(
    ctx: Querier,
    expectations: Iterable[SignalExpectation],
    baseline_at: datetime,
    *,
    timeout_s: float = 300,
    poll_s: float = 30,
) -> dict[str, bool]:
    """Wait up to `timeout_s` for every expectation; returns which ones were seen."""
    wanted = list(expectations)
    baselines = {e.name: await ctx.query(e.promql, baseline_at) for e in wanted}
    seen: dict[str, bool] = {e.name: False for e in wanted}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        for e in wanted:
            if not seen[e.name]:
                seen[e.name] = e.passes(baselines[e.name], await ctx.query(e.promql))
        if all(seen.values()) or loop.time() >= deadline:
            return seen
        await asyncio.sleep(poll_s)


async def back_to_baseline(
    ctx: Querier,
    expectations: Iterable[SignalExpectation],
    baseline_at: datetime,
    *,
    timeout_s: float = 600,
    poll_s: float = 30,
    tolerance: float = 0.2,
) -> bool:
    """Reset step 6: wait until every signal is within `tolerance` of its baseline (or timeout)."""
    wanted = list(expectations)
    baselines = {e.name: await ctx.query(e.promql, baseline_at) for e in wanted}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        ok = True
        for e in wanted:
            base = baselines[e.name]
            now = await ctx.query(e.promql)
            if base is None or now is None:
                continue  # no baseline or no traffic: nothing to compare
            if abs(now - base) > tolerance * max(abs(base), 1e-9):
                ok = False
        if ok:
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(poll_s)


BASELINE_LEAD = timedelta(minutes=1)
