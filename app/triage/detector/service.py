"""The anomaly detector (spec section 13): a minute loop inside the app.

Every 60 s: read the 12 signals, store the minute, score it against the robust baseline (last
360 clean minutes) and the Isolation Forest, and open an anomaly when either rule holds for 3
consecutive minutes. The anomaly goes to the alert intake in-process (the same path as
`POST /api/alerts/anomaly`). Nightly at 03:00 UTC: export yesterday, prune, retrain. Scoring
starts only with 7 days of clean history (`insufficient_history` until then).
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.mcp.telemetry.clients.grafana import Prometheus
from app.triage.api.alerts.intake import AlertIntake, AnomalyIn, AnomalySignal, normalise_anomaly
from app.triage.detector import history
from app.triage.detector.baseline import WINDOW_MIN, Stats, bad_z, breaches, stats
from app.triage.detector.forest import DELTA_MIN, ForestModel, Scaler, features, train
from app.triage.detector.signals import BY_NAME, NAMES, SIGNALS

log = get_logger(__name__)

TICK_S = 60.0
PERSIST_MIN = 3
COOLDOWN = timedelta(minutes=30)
MIN_CLEAN_MINUTES = 7 * 1440
RETRAIN_HOUR = 3
TOP_N = 5
TRAIN_DAYS = history.KEEP_DAYS


@dataclass
class Scored:
    at: datetime
    values: dict[str, float | None]
    z: dict[str, float]
    breached: list[str]
    if_score: float | None
    if_hit: bool
    baseline: dict[str, Stats] = field(default_factory=lambda: dict[str, Stats]())

    @property
    def anomalous(self) -> bool:
        return bool(self.breached) or self.if_hit


def ranked(s: Scored) -> list[str]:
    return sorted(s.z, key=lambda n: -bad_z(s.z[n], BY_NAME[n].bad))


class Detector:
    def __init__(
        self,
        engine: AsyncEngine,
        prom: Prometheus | None,
        intake: AlertIntake,
        *,
        clock: Callable[[], datetime] | None = None,
        min_clean_minutes: int = MIN_CLEAN_MINUTES,
    ) -> None:
        self._engine = engine
        self._prom = prom
        self._intake = intake
        self._clock = clock or (lambda: datetime.now(UTC))
        self._min_clean = min_clean_minutes
        self.model: ForestModel | None = None
        self._run = 0
        self._run_started: datetime | None = None
        self._last_fired: dict[str, datetime] = {}
        self._ready_checked: datetime | None = None
        self.ready = False
        self._last_retrain_day: str | None = None

    @property
    def configured(self) -> bool:
        return self._prom is not None

    def _require_prom(self) -> Prometheus:
        if self._prom is None:
            raise RuntimeError("the detector needs GRAFANA_PROM_URL and GRAFANA_READ_TOKEN")
        return self._prom

    @property
    def version(self) -> str | None:
        return self.model.version if self.model else None

    # ------------------------------------------------------------ reading
    async def current_values(self, at: datetime) -> dict[str, float | None]:
        prom = self._require_prom()

        async def one(promql: str) -> float | None:
            try:
                res = await prom.query(promql, at)
            except Exception:
                return None
            vals = [v for _, v in res if math.isfinite(v)]
            return vals[0] if vals else None

        values = await asyncio.gather(*(one(s.promql) for s in SIGNALS))
        return dict(zip(NAMES, values, strict=True))

    async def clean_window(
        self, at: datetime, minutes: int = WINDOW_MIN
    ) -> list[tuple[datetime, dict[str, float]]]:
        since = at - timedelta(minutes=minutes * 4)  # room for excluded minutes
        hist = await history.load(self._engine, since, at - timedelta(minutes=1))
        windows = await history.incident_windows(self._engine, since, at)
        return history.clean(hist, windows)[-minutes:]

    async def check_ready(self, at: datetime) -> bool:
        if self._ready_checked and at - self._ready_checked < timedelta(hours=1):
            return self.ready
        self._ready_checked = at
        async with self._engine.connect() as conn:
            n = await conn.scalar(
                text("SELECT count(*) FROM triage.signal_history WHERE signal = 'req_rate' AND value > 0")
            )
        self.ready = int(n or 0) >= self._min_clean
        if not self.ready:
            log.info("insufficient_history", clean_minutes=int(n or 0), needed=self._min_clean)
        return self.ready

    # ------------------------------------------------------------ scoring
    def score(
        self,
        at: datetime,
        values: dict[str, float | None],
        window: list[tuple[datetime, dict[str, float]]],
        before: dict[str, float | None],
    ) -> Scored:
        base: dict[str, Stats] = {}
        z: dict[str, float] = {}
        for sig in SIGNALS:
            st = stats(
                [v.get(sig.name) for _, v in window],
                self.model.scaler.medians.get(sig.name) if self.model else None,
            )
            x = values.get(sig.name)
            if st is None or x is None:
                continue
            base[sig.name] = st
            z[sig.name] = st.z(x)
        breached = [n for n, zz in z.items() if breaches(zz, BY_NAME[n].bad)]
        if_score: float | None = None
        if_hit = False
        if self.model is not None:
            if_score = self.model.score(features(self.model.names, values, before, at, self.model.scaler))
            if_hit = if_score > self.model.threshold
        return Scored(at, values, z, breached, if_score, if_hit, base)

    def update_run(self, s: Scored) -> bool:
        """Persistence: True on the PERSIST_MIN-th consecutive anomalous minute and after."""
        if not s.anomalous:
            self._run, self._run_started = 0, None
            return False
        self._run += 1
        self._run_started = self._run_started or s.at
        return self._run >= PERSIST_MIN

    async def incident_open(self) -> bool:
        async with self._engine.connect() as conn:
            n = await conn.scalar(
                text(
                    "SELECT count(*) FROM triage.incidents WHERE status NOT IN ('resolved', 'inconclusive', 'closed')"
                )
            )
        return int(n or 0) > 0

    def payload(self, s: Scored) -> AnomalyIn:
        top = ranked(s)[:TOP_N]
        started = self._run_started or s.at
        return AnomalyIn(
            fingerprint=f"anomaly:{top[0] if top else 'isolation_forest'}:{started.strftime('%Y%m%dT%H%M')}",
            detected_at=started,
            detector_version=self.version or "baseline-only",
            if_score=s.if_score,
            signals=[
                AnomalySignal(
                    name=n,
                    baseline=s.baseline[n].median,
                    current=float(s.values[n] or 0.0),
                    z=round(s.z[n], 2),
                    started_at=started,
                )
                for n in top
            ],
        )

    async def tick(self) -> AnomalyIn | None:
        at = history.minute(self._clock())
        values = await self.current_values(at)
        await history.record_minute(self._engine, at, values)
        if not await self.check_ready(at):
            return None
        window = await self.clean_window(at)
        prev = await history.load(
            self._engine, at - timedelta(minutes=DELTA_MIN), at - timedelta(minutes=DELTA_MIN)
        )
        before: dict[str, float | None] = {}
        for vals in prev.values():
            before.update(vals)
        s = self.score(at, values, window, before)
        for n, zz in s.z.items():
            METRICS.set("anomaly_score", bad_z(zz, BY_NAME[n].bad), signal=n)
        if s.if_score is not None:
            METRICS.set("anomaly_score", s.if_score, signal="isolation_forest")
        if not self.update_run(s):
            return None
        body = self.payload(s)
        top = body.signals[0].name if body.signals else "isolation_forest"
        last = self._last_fired.get(top)
        if last is not None and at - last < COOLDOWN and await self.incident_open():
            return None
        self._last_fired[top] = at
        result = await self._intake.submit(normalise_anomaly(body))
        log.info("anomaly_opened", top_signal=top, result=result.action, if_score=s.if_score)
        return body

    # ------------------------------------------------------------ training
    async def load_model(self) -> None:
        async with self._engine.connect() as conn:
            blob = await conn.scalar(
                text("SELECT blob FROM triage.detector_models ORDER BY trained_at DESC LIMIT 1")
            )
        if blob is not None:
            try:
                self.model = ForestModel.loads(bytes(blob))
                log.info("detector_model_loaded", version=self.model.version)
            except Exception as exc:
                log.warning("detector_model_unreadable", error_type=type(exc).__name__)

    async def retrain(self, now: datetime) -> dict[str, Any] | None:
        since = now - timedelta(days=TRAIN_DAYS)
        hist = await history.load(self._engine, since, now)
        clean_rows = history.clean(hist, await history.incident_windows(self._engine, since, now))
        if len(clean_rows) < self._min_clean:
            log.info("insufficient_history", clean_minutes=len(clean_rows), needed=self._min_clean)
            return None
        by_signal = {n: st for n in NAMES if (st := stats([v.get(n) for _, v in clean_rows])) is not None}
        scaler = Scaler.from_stats(by_signal)
        rows: list[list[float]] = []
        for ts, values in clean_rows:
            before = hist.get(ts - timedelta(minutes=DELTA_MIN), {})
            rows.append(features(NAMES, dict(values), dict(before), ts, scaler))
        async with self._engine.connect() as conn:
            count = await conn.scalar(
                text("SELECT count(*) FROM triage.detector_models WHERE version LIKE :p"),
                {"p": f"{now.date().isoformat()}-%"},
            )
        version = f"{now.date().isoformat()}-{int(count or 0) + 1}"
        model, metrics = train(version, rows, scaler, NAMES)
        async with self._engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO triage.detector_models (version, blob, trained_at, metrics) "
                    "VALUES (:v, :b, :t, CAST(:m AS JSONB))"
                ),
                {"v": version, "b": model.dumps(), "t": now, "m": json.dumps(metrics)},
            )
        self.model = model
        log.info("detector_retrained", version=version, **metrics)
        return metrics

    async def nightly(self, now: datetime) -> None:
        prom = self._require_prom()
        yesterday = (now - timedelta(days=1)).date()
        try:
            n = await history.export_day(self._engine, prom, yesterday)
            pruned = await history.prune(self._engine, now)
            log.info("signal_export", rows=n, pruned=pruned)
        except Exception as exc:
            log.warning("signal_export_failed", error_type=type(exc).__name__)
        await self.retrain(now)

    def due_for_retrain(self, now: datetime) -> bool:
        day = now.date().isoformat()
        return now.hour == RETRAIN_HOUR and self._last_retrain_day != day

    # ------------------------------------------------------------ task
    async def run(self, stop: asyncio.Event) -> None:
        from app.common.tasks import sleep_or_stop

        await self.load_model()
        while not stop.is_set():
            try:
                now = self._clock()
                if self.due_for_retrain(now):
                    self._last_retrain_day = now.date().isoformat()
                    await self.nightly(now)
                await self.tick()
            except Exception as exc:
                log.warning("detector_tick_failed", error_type=type(exc).__name__)
            await sleep_or_stop(stop, TICK_S)
