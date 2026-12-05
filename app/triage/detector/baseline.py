"""Robust rolling baseline (spec section 13, model 1): median and MAD per signal.

z = (x - median) / (1.4826 * MAD + eps), eps = 1% of the signal's global median (or a small
floor when that median is 0). Only the signal's bad direction counts.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

MAD_SCALE = 1.4826
WINDOW_MIN = 360
Z_THRESHOLD = 4.0
EPS_FLOOR = 1e-6


@dataclass(frozen=True)
class Stats:
    median: float
    mad: float
    eps: float

    def z(self, x: float) -> float:
        return (x - self.median) / (MAD_SCALE * self.mad + self.eps)


def clean(values: Sequence[float | None]) -> np.ndarray:
    arr = np.array([v for v in values if v is not None and math.isfinite(v)], dtype=float)
    return arr


def stats(window: Sequence[float | None], global_median: float | None = None) -> Stats | None:
    arr = clean(window)
    if arr.size == 0:
        return None
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    gm = abs(global_median if global_median is not None else med)
    return Stats(med, mad, max(0.01 * gm, EPS_FLOOR))


def bad_z(z: float, bad: str) -> float:
    """The z-score in the bad direction (positive = worse), 0 when the signal moved the good way."""
    return max(z, 0.0) if bad == "up" else max(-z, 0.0)


def breaches(z: float, bad: str, threshold: float = Z_THRESHOLD) -> bool:
    return bad_z(z, bad) > threshold
