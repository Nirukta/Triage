"""Offline detector evaluation (spec section 13, "Evaluation").

    uv run python -m eval.detector [--manifests chaos/manifests] [--clean-days 3]

Replays `triage.signal_history` minute by minute through the detector's two rules (robust z-scores
over the previous 6 hours, and the latest IsolationForest model), with the 3-minute persistence
rule, and compares four detectors against the chaos manifests: fixed Grafana alerts, robust only,
forest only, and combined. Reports per scenario (detected, delay) and in aggregate: recall within
the deadline (5 min; 15 min for the quality scenarios S11-S13, S15), silent-failure recall, and
false alarms per clean day over held-out days without any injection or incident.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.triage.detector.baseline import WINDOW_MIN, breaches, stats
from app.triage.detector.forest import DELTA_MIN, ForestModel, features
from app.triage.detector.service import PERSIST_MIN
from app.triage.detector.signals import BY_NAME, NAMES

Minutes = dict[datetime, dict[str, float]]
METHODS = ("fixed", "robust", "forest", "combined")
QUALITY = frozenset({"S11", "S12", "S13", "S15"})
SILENT = QUALITY
TARGETS = {"recall": 0.9, "silent_recall": 0.75, "false_alarms_per_day": 1.0}
REPORTS = Path(__file__).resolve().parent / "reports"


@dataclass(frozen=True)
class Flags:
    robust: bool
    forest: bool

    @property
    def combined(self) -> bool:
        return self.robust or self.forest


def deadline_s(scenario: str) -> int:
    return 900 if scenario in QUALITY else 300


class Series:
    """Signal values aligned to sorted minutes (NaN where missing), for fast 6-hour windows."""

    def __init__(self, minutes: Minutes) -> None:
        self.minutes = minutes
        self.times = sorted(minutes)
        self.values = {
            n: np.array([minutes[t].get(n, np.nan) for t in self.times], dtype=float) for n in NAMES
        }

    def flags(self, i: int, model: ForestModel | None) -> Flags:
        t = self.times[i]
        lo = bisect.bisect_left(self.times, t - timedelta(minutes=WINDOW_MIN))
        now = self.minutes[t]
        robust = False
        for n in NAMES:
            v = now.get(n)
            if v is None:
                continue
            s = stats(self.values[n][lo:i].tolist())
            if s is not None and breaches(s.z(v), BY_NAME[n].bad):
                robust = True
                break
        forest = False
        if model is not None:
            before = self.minutes.get(t - timedelta(minutes=DELTA_MIN), {})
            row = features(model.names, dict(now), dict(before), t, model.scaler)
            forest = model.score(row) > model.threshold
        return Flags(robust, forest)


def persisted(series: list[tuple[datetime, bool]], persist: int = PERSIST_MIN) -> list[datetime]:
    """Minutes at which a run of `persist` consecutive anomalous minutes completes (episode starts)."""
    out: list[datetime] = []
    run = 0
    for t, flag in series:
        run = run + 1 if flag else 0
        if run == persist:
            out.append(t)
    return out


def first_after(times: Iterable[datetime], start: datetime, limit_s: int) -> float | None:
    for t in sorted(times):
        delay = (t - start).total_seconds()
        if 0 <= delay <= limit_s:
            return delay
    return None


def evaluate(
    manifests: list[dict[str, Any]],
    minutes: Minutes,
    model: ForestModel | None,
    fixed_alerts: list[datetime],
    clean_days: list[date],
) -> dict[str, Any]:
    series = Series(minutes)
    ordered = series.times
    flags = {t: series.flags(i, model) for i, t in enumerate(ordered)}
    episodes = {
        "robust": persisted([(t, flags[t].robust) for t in ordered]),
        "forest": persisted([(t, flags[t].forest) for t in ordered]),
        "combined": persisted([(t, flags[t].combined) for t in ordered]),
        "fixed": sorted(fixed_alerts),
    }
    cases: list[dict[str, Any]] = []
    for m in manifests:
        injected = datetime.fromisoformat(str(m["injected_at"]))
        limit = deadline_s(str(m["scenario"]))
        row: dict[str, Any] = {
            "scenario": m["scenario"],
            "variant": m.get("variant", "clean"),
            "run_id": m.get("run_id"),
        }
        for method in METHODS:
            delay = first_after(episodes[method], injected, limit)
            row[method] = {"detected": delay is not None, "delay_s": delay}
        cases.append(row)

    def recall(method: str, only: frozenset[str] | None = None) -> float | None:
        chosen = [c for c in cases if only is None or c["scenario"] in only]
        return (sum(c[method]["detected"] for c in chosen) / len(chosen)) if chosen else None

    def false_alarms(method: str) -> float | None:
        if not clean_days:
            return None
        days = set(clean_days)
        return sum(1 for t in episodes[method] if t.date() in days) / len(days)

    summary = {
        method: {
            "recall": recall(method),
            "silent_recall": recall(method, SILENT),
            "false_alarms_per_day": false_alarms(method),
        }
        for method in METHODS
    }
    return {
        "cases": cases,
        "summary": summary,
        "targets": TARGETS,
        "clean_days": [d.isoformat() for d in clean_days],
    }


# ------------------------------------------------------------------ reporting (pure)
LABELS = {
    "fixed": "Fixed alerts",
    "robust": "Robust baseline",
    "forest": "Isolation Forest",
    "combined": "Combined",
}


def _pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.0f}%"


def comparison_markdown(report: dict[str, Any]) -> str:
    """The four-way comparison table and the per-scenario detection delays."""
    targets = report.get("targets", TARGETS)
    lines = [
        "| Detector | Recall | Silent-failure recall | False alarms / clean day |",
        "| --- | --- | --- | --- |",
    ]
    for method in METHODS:
        s = report["summary"].get(method, {})
        fa = s.get("false_alarms_per_day")
        lines.append(
            f"| {LABELS[method]} | {_pct(s.get('recall'))} | {_pct(s.get('silent_recall'))} | "
            f"{'-' if fa is None else f'{fa:.2f}'} |"
        )
    lines += [
        "",
        f"Targets: recall >= {_pct(targets['recall'])}, silent-failure recall >= {_pct(targets['silent_recall'])}, "
        f"false alarms <= {targets['false_alarms_per_day']:.0f} per clean day "
        f"({len(report.get('clean_days', []))} held-out clean days).",
        "",
        "| Scenario | Variant | " + " | ".join(LABELS[m] for m in METHODS) + " |",
        "| --- | --- | " + " | ".join("---" for _ in METHODS) + " |",
    ]
    for case in sorted(report.get("cases", []), key=lambda c: (str(c["scenario"]), str(c.get("variant")))):
        cells: list[str] = []
        for method in METHODS:
            hit = case.get(method) or {}
            cells.append(f"{hit['delay_s'] / 60:.1f} min" if hit.get("detected") else "missed")
        lines.append(f"| {case['scenario']} | {case.get('variant', 'clean')} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def meets_targets(report: dict[str, Any], method: str = "combined") -> dict[str, bool | None]:
    s = report["summary"].get(method, {})
    t = report.get("targets", TARGETS)

    def at_least(v: float | None, target: float) -> bool | None:
        return None if v is None else v >= target

    fa = s.get("false_alarms_per_day")
    return {
        "recall": at_least(s.get("recall"), t["recall"]),
        "silent_recall": at_least(s.get("silent_recall"), t["silent_recall"]),
        "false_alarms_per_day": None if fa is None else fa <= t["false_alarms_per_day"],
    }


# ------------------------------------------------------------------ loading
def load_manifests(directory: Path) -> list[dict[str, Any]]:
    return [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(directory.glob("*.json"))
        if p.name != "active.json"
    ]


async def load_inputs(
    engine: AsyncEngine, manifests: list[dict[str, Any]], clean_day_count: int
) -> tuple[Minutes, ForestModel | None, list[datetime], list[date]]:
    from app.triage.detector import history

    async with engine.connect() as conn:
        bounds = (await conn.execute(text("SELECT min(ts), max(ts) FROM triage.signal_history"))).first()
        blob = await conn.scalar(
            text("SELECT blob FROM triage.detector_models ORDER BY trained_at DESC LIMIT 1")
        )
        fixed = [
            r[0].astimezone(UTC)
            for r in await conn.execute(text("SELECT starts_at FROM triage.alerts WHERE source = 'grafana'"))
        ]
        busy = {
            r[0].astimezone(UTC).date()
            for r in await conn.execute(text("SELECT opened_at FROM triage.incidents"))
        }
    if bounds is None or bounds[0] is None:
        return {}, None, fixed, []
    first, last = bounds[0].astimezone(UTC), bounds[1].astimezone(UTC)
    minutes = await history.load(engine, first, last)
    busy |= {datetime.fromisoformat(str(m["injected_at"])).date() for m in manifests}
    days = sorted(
        d
        for d in {t.date() for t in minutes}
        if d not in busy and datetime.combine(d, time(), UTC) > first + timedelta(minutes=WINDOW_MIN)
    )
    clean = days[-clean_day_count:] if clean_day_count else []
    model = ForestModel.loads(bytes(blob)) if blob is not None else None
    return minutes, model, fixed, clean


async def main(manifest_dir: Path, clean_day_count: int) -> dict[str, Any]:
    from app.common.db import database_url, make_engine
    from app.common.settings import DatabaseSettings

    manifests = load_manifests(manifest_dir)
    engine = make_engine(database_url(DatabaseSettings()))
    try:
        minutes, model, fixed, clean = await load_inputs(engine, manifests, clean_day_count)
    finally:
        await engine.dispose()
    report = evaluate(manifests, minutes, model, fixed, clean)
    REPORTS.mkdir(parents=True, exist_ok=True)
    out = REPORTS / f"detector-{datetime.now(UTC):%Y%m%d}.json"
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    out.with_suffix(".md").write_text(comparison_markdown(report) + "\n", encoding="utf-8")
    for method, s in report["summary"].items():
        print(
            f"{method:<9} recall={s['recall']} silent={s['silent_recall']} false/day={s['false_alarms_per_day']}"
        )
    print(f"report: {out}")
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--manifests", type=Path, default=Path("chaos/manifests"))
    p.add_argument("--clean-days", type=int, default=3)
    a = p.parse_args()
    asyncio.run(main(a.manifests, a.clean_days))
