"""Cohen's kappa between human labels and judge verdicts (spec section 14, "Judge calibration").

    uv run python -m eval.judge.kappa [--run RUN_ID]

Needs at least 60 labelled cases (`eval.judge.label`). Below 0.8: revise rubric.md and re-score.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import Sequence

from sqlalchemy import text

from app.common.db import database_url, make_engine
from app.common.settings import DatabaseSettings

LABELS = ("correct", "partial", "wrong")
MIN_CASES = 60


def cohen_kappa(a: Sequence[str], b: Sequence[str]) -> float:
    if len(a) != len(b) or not a:
        raise ValueError("need two equal, non-empty label lists")
    n = len(a)
    observed = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


async def main(run_id: str | None) -> None:
    engine = make_engine(database_url(DatabaseSettings()))
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT human_label, judge->>'top1_verdict' FROM triage.eval_results "
                        "WHERE human_label IS NOT NULL AND judge ? 'top1_verdict' "
                        "AND (CAST(:r AS TEXT) IS NULL OR run_id = :r)"
                    ),
                    {"r": run_id},
                )
            ).all()
    finally:
        await engine.dispose()
    human = [str(r[0]) for r in rows]
    judged = [str(r[1]) for r in rows]
    print(f"labelled cases: {len(human)} (need {MIN_CASES})")
    if human:
        k = cohen_kappa(human, judged)
        print(f"kappa: {k:.3f}" + ("" if k >= 0.8 else "  -> below 0.8: revise rubric.md and re-score"))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--run")
    asyncio.run(main(p.parse_args().run))
