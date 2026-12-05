# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""Isolation Forest over the 12 signals (spec section 13, model 2).

Features per minute: the 12 signals robust-scaled with the baseline, their 5-minute deltas
(also scaled), and sin/cos of the minute of day. `if_score` is the negated
`score_samples` (higher = more anomalous); the threshold is the 99.5th percentile of the
training scores.
"""

from __future__ import annotations

import io
import math
import pickle
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np
from sklearn.ensemble import IsolationForest

from app.triage.detector.baseline import MAD_SCALE, Stats

N_ESTIMATORS = 200
THRESHOLD_PCT = 99.5
DELTA_MIN = 5


@dataclass(frozen=True)
class Scaler:
    medians: dict[str, float]
    scales: dict[str, float]

    @classmethod
    def from_stats(cls, by_signal: dict[str, Stats]) -> Scaler:
        return cls(
            {k: s.median for k, s in by_signal.items()},
            {k: MAD_SCALE * s.mad + s.eps for k, s in by_signal.items()},
        )

    def scale(self, name: str, x: float) -> float:
        return (x - self.medians.get(name, 0.0)) / (self.scales.get(name, 1.0) or 1.0)


def features(
    names: tuple[str, ...],
    now: dict[str, float | None],
    before: dict[str, float | None],
    at: datetime,
    scaler: Scaler,
) -> list[float]:
    """One feature row; a missing value counts as the baseline (scaled 0, delta 0)."""
    row: list[float] = []
    for n in names:
        v = now.get(n)
        row.append(scaler.scale(n, v) if v is not None and math.isfinite(v) else 0.0)
    for n in names:
        v, b = now.get(n), before.get(n)
        ok = v is not None and b is not None and math.isfinite(v) and math.isfinite(b)
        row.append((v - b) / (scaler.scales.get(n, 1.0) or 1.0) if ok else 0.0)  # type: ignore[operator]
    minute = at.hour * 60 + at.minute
    row.extend([math.sin(2 * math.pi * minute / 1440), math.cos(2 * math.pi * minute / 1440)])
    return row


@dataclass
class ForestModel:
    version: str
    forest: IsolationForest
    threshold: float
    scaler: Scaler
    names: tuple[str, ...]

    def score(self, row: list[float]) -> float:
        return float(-self.forest.score_samples(np.array([row]))[0])

    def dumps(self) -> bytes:
        buf = io.BytesIO()
        pickle.dump(self, buf, protocol=pickle.HIGHEST_PROTOCOL)
        return buf.getvalue()

    @staticmethod
    def loads(blob: bytes) -> ForestModel:
        # Only the app writes `triage.detector_models` (no other role has INSERT on it).
        model = pickle.loads(blob)  # noqa: S301
        if not isinstance(model, ForestModel):
            raise TypeError("not a detector model")
        return model


def train(
    version: str, rows: list[list[float]], scaler: Scaler, names: tuple[str, ...]
) -> tuple[ForestModel, dict[str, Any]]:
    x = np.array(rows, dtype=float)
    forest = IsolationForest(n_estimators=N_ESTIMATORS, contamination="auto", random_state=42)
    forest.fit(x)
    scores = -forest.score_samples(x)
    threshold = float(np.percentile(scores, THRESHOLD_PCT))
    metrics = {"rows": len(rows), "threshold": threshold, "score_p50": float(np.median(scores))}
    return ForestModel(version, forest, threshold, scaler, names), metrics
