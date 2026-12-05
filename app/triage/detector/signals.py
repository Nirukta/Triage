"""The 12 detector signals (spec section 13), as PromQL at 1-minute resolution.

`bad` is the direction that counts as an anomaly (`up`: rising is bad; `down`: falling is bad).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

H = "http_server_request_duration_seconds"
Q = 'service="quill-api"'


@dataclass(frozen=True)
class Signal:
    name: str
    promql: str
    bad: Literal["up", "down"]


SIGNALS: tuple[Signal, ...] = (
    Signal(
        "error_ratio",
        f'sum(rate({H}_count{{{Q},http_response_status_code=~"5.."}}[2m])) / sum(rate({H}_count{{{Q}}}[2m]))',
        "up",
    ),
    Signal(
        "p95_chat",
        f'histogram_quantile(0.95, sum by (le) (rate({H}_bucket{{{Q},http_route=~".*/messages"}}[2m])))',
        "up",
    ),
    Signal(
        "p95_other",
        f'histogram_quantile(0.95, sum by (le) (rate({H}_bucket{{{Q},http_route!~".*/messages"}}[2m])))',
        "up",
    ),
    Signal("req_rate", f"sum(rate({H}_count{{{Q}}}[2m]))", "down"),
    Signal("db_pool_in_use", "max(quill_db_pool_in_use)", "up"),
    Signal(
        "cache_hit_ratio",
        'sum(rate(quill_cache_requests_total{result="hit"}[5m])) / sum(rate(quill_cache_requests_total[5m]))',
        "down",
    ),
    Signal("oldest_job_age", "max(quill_queue_oldest_job_age_seconds)", "up"),
    Signal(
        "tokens_per_request",
        'sum(rate(quill_llm_tokens_total{feature="chat",direction="in"}[5m])) '
        '/ sum(rate(quill_llm_requests_total{feature="chat"}[5m]))',
        "up",
    ),
    Signal("cost_per_min", "sum(rate(quill_llm_cost_usd_total[5m])) * 60", "up"),
    Signal(
        "llm_429_ratio",
        'sum(rate(quill_llm_requests_total{outcome="rate_limited"}[5m])) / sum(rate(quill_llm_requests_total[5m]))',
        "up",
    ),
    Signal(
        "retrieval_top_score_p50",
        "histogram_quantile(0.5, sum by (le) (rate(quill_retrieval_top_score_bucket[15m])))",
        "down",
    ),
    Signal(
        "thumbs_down_ratio",
        'sum(rate(quill_feedback_total{rating="down"}[15m])) / sum(rate(quill_feedback_total[15m]))',
        "up",
    ),
)
NAMES: tuple[str, ...] = tuple(s.name for s in SIGNALS)
BY_NAME = {s.name: s for s in SIGNALS}
