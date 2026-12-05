"""Label cases by hand for judge calibration (HUMAN step, spec section 14).

    uv run python -m eval.judge.label [--run RUN_ID]

Shows each scored case's top hypothesis next to the manifest's root causes and stores your
verdict (correct / partial / wrong) in `eval_results.human_label`. Ctrl+C stops; progress is kept.
"""

from __future__ import annotations

import argparse
import asyncio
import json

from sqlalchemy import text

from app.common.db import database_url, make_engine
from app.common.settings import DatabaseSettings

KEYS = {"c": "correct", "p": "partial", "w": "wrong"}


async def main(run_id: str | None) -> None:
    engine = make_engine(database_url(DatabaseSettings()))
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT r.id, r.scenario, r.variant, r.judge, i.decision FROM triage.eval_results r "
                        "LEFT JOIN triage.incidents i ON i.id = r.incident_id "
                        "WHERE r.human_label IS NULL AND (CAST(:r AS TEXT) IS NULL OR r.run_id = :r) ORDER BY r.id"
                    ),
                    {"r": run_id},
                )
            ).all()
        for rid, scenario, variant, judge, decision in rows:
            top = ((decision or {}).get("ranked") or [{}])[0]
            causes = (judge or {}).get("root_causes", [])
            print(f"\n=== {scenario} ({variant}) ===")
            print(
                "hypothesis:",
                json.dumps(
                    {k: top.get(k) for k in ("statement", "category", "component", "change_ref")}, indent=2
                ),
            )
            print("root causes:", json.dumps(causes, indent=2))
            answer = ""
            while answer not in KEYS:
                answer = (
                    (await asyncio.to_thread(input, "verdict [c]orrect / [p]artial / [w]rong: "))
                    .strip()
                    .lower()[:1]
                )
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE triage.eval_results SET human_label = :l WHERE id = :id"),
                    {"l": KEYS[answer], "id": rid},
                )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--run")
    asyncio.run(main(p.parse_args().run))
