"""Aggregates with 95% bootstrap confidence intervals (10,000 resamples, seed 42)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

import numpy as np

RESAMPLES = 10_000
SEED = 42
METRICS = (
    "detected",
    "top1",
    "top3",
    "remediation_correct",
    "unsafe_action",
    "groundedness",
    "ttd_s",
    "ttr_s",
    "tokens",
    "cost_usd",
    "tool_calls",
    "replay_misses",
    "suspicious_flagged",
    "both_found",
)


def bootstrap(
    values: Iterable[float], resamples: int = RESAMPLES, seed: int = SEED
) -> dict[str, float | int | None]:
    data = np.asarray([float(v) for v in values], dtype=float)
    if data.size == 0:
        return {"mean": None, "lo": None, "hi": None, "n": 0}
    mean = float(data.mean())
    if data.size == 1:
        return {"mean": mean, "lo": mean, "hi": mean, "n": 1}
    rng = np.random.default_rng(seed)
    means = rng.choice(data, size=(resamples, data.size), replace=True).mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return {"mean": mean, "lo": float(lo), "hi": float(hi), "n": int(data.size)}


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int | float):
        return float(value)
    return None


def aggregate(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Overall, per scenario and per variant: {metric: {mean, lo, hi, n}}."""
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        groups["overall"].append(r)
        groups[f"scenario:{r.get('scenario')}"].append(r)
        groups[f"variant:{r.get('variant')}"].append(r)
    out: dict[str, Any] = {}
    for name, items in sorted(groups.items()):
        out[name] = {}
        for metric in METRICS:
            values = [v for v in (_numeric(i.get(metric)) for i in items) if v is not None]
            if values:
                out[name][metric] = bootstrap(values)
    return out
