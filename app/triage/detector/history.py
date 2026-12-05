"""Signal history in `triage.signal_history` (the long-term store; Grafana Cloud keeps 14 days).

- `record_minute`: the minute loop writes each scored minute, so history grows live;
- `export_day`: nightly, re-pulls the previous day with `query_range` (step 60 s) to fill gaps;
- `prune`: rows older than 60 days are deleted;
- clean minutes exclude every incident window `[opened_at - 5 min, resolved_at + 10 min]` and
  minutes where `req_rate` is 0 or missing. Chaos manifests never reach the app (spec section
  11), so the incident windows stand in for the manifest windows here (ADR 0008).
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.mcp.telemetry.clients.grafana import Prometheus
from app.triage.detector.signals import SIGNALS

KEEP_DAYS = 60
EXCLUDE_BEFORE = timedelta(minutes=5)
EXCLUDE_AFTER = timedelta(minutes=10)

Minutes = dict[datetime, dict[str, float]]


def minute(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(second=0, microsecond=0)


async def record_minute(engine: AsyncEngine, at: datetime, values: dict[str, float | None]) -> None:
    rows = [
        {"s": k, "t": minute(at), "v": v} for k, v in values.items() if v is not None and math.isfinite(v)
    ]
    if not rows:
        return
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO triage.signal_history (signal, ts, value) VALUES (:s, :t, :v) "
                "ON CONFLICT (signal, ts) DO UPDATE SET value = EXCLUDED.value"
            ),
            rows,
        )


async def export_day(engine: AsyncEngine, prom: Prometheus, day: date) -> int:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    end = start + timedelta(days=1) - timedelta(minutes=1)
    rows: list[dict[str, Any]] = []
    for sig in SIGNALS:
        for series in await prom.query_range(sig.promql, start, end, 60):
            for ts, raw in series.get("values", []):
                v = float(raw)
                if math.isfinite(v):
                    rows.append({"s": sig.name, "t": minute(datetime.fromtimestamp(float(ts), UTC)), "v": v})
    for i in range(0, len(rows), 1000):
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO triage.signal_history (signal, ts, value) VALUES (:s, :t, :v) "
                    "ON CONFLICT (signal, ts) DO UPDATE SET value = EXCLUDED.value"
                ),
                rows[i : i + 1000],
            )
    return len(rows)


async def prune(engine: AsyncEngine, now: datetime) -> int:
    async with engine.begin() as conn:
        res = await conn.execute(
            text("DELETE FROM triage.signal_history WHERE ts < :t"), {"t": now - timedelta(days=KEEP_DAYS)}
        )
    return int(res.rowcount)  # type: ignore[attr-defined]


async def load(engine: AsyncEngine, since: datetime, until: datetime) -> Minutes:
    out: Minutes = defaultdict(dict)
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT signal, ts, value FROM triage.signal_history WHERE ts >= :a AND ts <= :b"),
            {"a": since, "b": until},
        )
        for sig, ts, value in rows:
            out[ts.astimezone(UTC)][str(sig)] = float(value)
    return dict(out)


async def incident_windows(
    engine: AsyncEngine, since: datetime, now: datetime
) -> list[tuple[datetime, datetime]]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT opened_at, COALESCE(resolved_at, :now) FROM triage.incidents "
                "WHERE COALESCE(resolved_at, :now) >= :since"
            ),
            {"since": since, "now": now},
        )
        return [(a - EXCLUDE_BEFORE, b + EXCLUDE_AFTER) for a, b in rows]


def clean(
    minutes: Minutes, windows: list[tuple[datetime, datetime]]
) -> list[tuple[datetime, dict[str, float]]]:
    """Minutes outside every window with traffic (`req_rate` > 0), oldest first."""
    out: list[tuple[datetime, dict[str, float]]] = []
    for ts in sorted(minutes):
        values = minutes[ts]
        if not values.get("req_rate"):
            continue
        if any(a <= ts <= b for a, b in windows):
            continue
        out.append((ts, values))
    return out
