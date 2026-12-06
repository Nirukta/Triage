"""Reciprocal rank fusion (RRF) of ranked result lists."""

from __future__ import annotations

from collections.abc import Hashable, Sequence

RRF_K = 60


def rrf[T: Hashable](
    rankings: Sequence[Sequence[T]], k: int = RRF_K, limit: int | None = None
) -> list[tuple[T, float]]:
    """Fuse rankings: score(d) = Σ 1 / (k + rank_i(d)), rank starting at 1. Ties keep first-seen order."""
    scores: dict[T, float] = {}
    order: dict[T, int] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
            order.setdefault(item, len(order))
    fused = sorted(scores.items(), key=lambda kv: (-kv[1], order[kv[0]]))
    return fused[:limit] if limit is not None else fused
