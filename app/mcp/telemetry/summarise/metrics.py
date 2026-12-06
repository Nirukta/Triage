"""Metric series summaries (spec section 8, `query_metrics` / `top_changed_metrics`).

Per series: `{labels, baseline: {median, p95}, incident: {median, p95}, change_point,
change_ratio, sparkline (30 points)}`. The baseline window is the same-length window immediately
before `start`. The change point is the split that best separates the incident window into two
means (a single least-squares split), reported only when the shift is material.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import numpy as np

SPARK_POINTS = 30
EPS = 1e-9


def values_of(series: dict[str, Any]) -> list[tuple[float, float]]:
    """Prometheus matrix values → `[(ts, value)]`, NaN/Inf dropped."""
    out: list[tuple[float, float]] = []
    for ts, raw in series.get("values", []):
        try:
            v = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(v):
            out.append((float(ts), v))
    return out


def label_key(labels: dict[str, str]) -> str:
    return ",".join(f"{k}={v}" for k, v in sorted(labels.items()) if k != "__name__")


def _stats(vals: list[float]) -> dict[str, float | None]:
    if not vals:
        return {"median": None, "p95": None}
    arr = np.asarray(vals, dtype=float)
    return {"median": _round(float(np.median(arr))), "p95": _round(float(np.percentile(arr, 95)))}


def _round(v: float) -> float:
    if v == 0 or not math.isfinite(v):
        return v
    digits = max(0, 3 - math.floor(math.log10(abs(v))))
    return round(v, min(digits, 6))


def sparkline(vals: list[float], points: int = SPARK_POINTS) -> list[float]:
    if not vals:
        return []
    if len(vals) <= points:
        return [_round(v) for v in vals]
    chunks = np.array_split(np.asarray(vals, dtype=float), points)
    return [_round(float(c.mean())) for c in chunks if len(c)]


def change_point(points: list[tuple[float, float]], min_seg: int = 3) -> datetime | None:
    """Least-squares single split; returns the first timestamp of the second segment."""
    if len(points) < 2 * min_seg:
        return None
    vals = np.asarray([v for _, v in points], dtype=float)
    total_sse = float(((vals - vals.mean()) ** 2).sum())
    if total_sse <= EPS:
        return None
    best_i, best_sse = -1, total_sse
    for i in range(min_seg, len(vals) - min_seg + 1):
        a, b = vals[:i], vals[i:]
        sse = float(((a - a.mean()) ** 2).sum() + ((b - b.mean()) ** 2).sum())
        if sse < best_sse:
            best_i, best_sse = i, sse
    # material: the split explains at least half the variance and the means differ by > 10%
    if best_i < 0 or best_sse > 0.5 * total_sse:
        return None
    m1, m2 = vals[:best_i].mean(), vals[best_i:].mean()
    if abs(m2 - m1) <= 0.1 * max(abs(m1), abs(m2), EPS):
        return None
    return datetime.fromtimestamp(points[best_i][0], UTC)


def change_ratio(baseline_median: float | None, incident_median: float | None) -> float:
    if incident_median is None:
        return 1.0
    base = baseline_median if baseline_median is not None else 0.0
    if abs(base) <= EPS:
        return 1.0 if abs(incident_median) <= EPS else 1e6
    return _round(incident_median / base)


def summarise_series(incident: dict[str, Any], baseline: dict[str, Any] | None) -> dict[str, Any]:
    labels = {k: v for k, v in incident.get("metric", {}).items() if k != "__name__"}
    inc_pts = values_of(incident)
    base_pts = values_of(baseline) if baseline else []
    inc = _stats([v for _, v in inc_pts])
    base = _stats([v for _, v in base_pts])
    cp = change_point(inc_pts)
    return {
        "labels": labels,
        "baseline": base,
        "incident": inc,
        "change_point": cp.isoformat() if cp else None,
        "change_ratio": change_ratio(base["median"], inc["median"]),
        "sparkline": sparkline([v for _, v in inc_pts]),
    }


def summarise_matrix(incident: list[dict[str, Any]], baseline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key = {label_key(s.get("metric", {})): s for s in baseline}
    return [summarise_series(s, by_key.get(label_key(s.get("metric", {})))) for s in incident]


def change_magnitude(summary: dict[str, Any]) -> float:
    ratio = float(summary.get("change_ratio") or 1.0)
    return abs(math.log(max(ratio, 1e-6)))
