"""Anomaly detector: baseline z-scores, direction, persistence, forest, clean-minute filter."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest

from app.triage.detector import history
from app.triage.detector.baseline import bad_z, breaches, stats
from app.triage.detector.forest import ForestModel, Scaler, features, train
from app.triage.detector.service import PERSIST_MIN, Detector, ranked
from app.triage.detector.signals import NAMES, SIGNALS

T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


def normal(rng: random.Random) -> dict[str, float]:
    return {
        "error_ratio": abs(rng.gauss(0.005, 0.002)),
        "p95_chat": rng.gauss(2.0, 0.2),
        "p95_other": rng.gauss(0.2, 0.02),
        "req_rate": rng.gauss(0.5, 0.05),
        "db_pool_in_use": rng.choice([1, 2, 2, 3]),
        "cache_hit_ratio": rng.gauss(0.3, 0.03),
        "oldest_job_age": rng.gauss(5, 2),
        "tokens_per_request": rng.gauss(1800, 80),
        "cost_per_min": abs(rng.gauss(0.01, 0.001)),
        "llm_429_ratio": abs(rng.gauss(0.002, 0.001)),
        "retrieval_top_score_p50": rng.gauss(0.75, 0.02),
        "thumbs_down_ratio": abs(rng.gauss(0.05, 0.01)),
    }


def window(n: int = 360, seed: int = 1) -> list[tuple[datetime, dict[str, float]]]:
    rng = random.Random(seed)
    return [(T0 - timedelta(minutes=n - i), normal(rng)) for i in range(n)]


def detector() -> Detector:
    return Detector(None, None, None, min_clean_minutes=10)  # type: ignore[arg-type]


def test_signals_are_the_twelve_from_the_spec() -> None:
    assert len(SIGNALS) == 12 and len(set(NAMES)) == 12
    assert {s.name for s in SIGNALS if s.bad == "down"} == {
        "req_rate",
        "cache_hit_ratio",
        "retrieval_top_score_p50",
    }


def test_robust_stats_and_direction() -> None:
    st = stats([1.0, 1.0, 1.1, 0.9, 1.0, 50.0])  # one outlier barely moves median/MAD
    assert st is not None and st.median == 1.0 and st.mad == pytest.approx(0.05, abs=1e-9)
    assert st.z(2.0) > 4
    assert bad_z(5.0, "up") == 5.0 and bad_z(-5.0, "up") == 0.0
    assert bad_z(-5.0, "down") == 5.0 and bad_z(5.0, "down") == 0.0
    assert breaches(4.5, "up") and not breaches(4.5, "down")
    assert stats([None, float("nan")]) is None
    flat = stats([0.0, 0.0, 0.0])
    assert flat is not None and flat.eps > 0 and flat.z(0.0) == 0.0


def test_score_flags_only_bad_directions() -> None:
    d = detector()
    w = window()
    now = normal(random.Random(9))
    s = d.score(T0, dict(now), w, {})
    assert not s.anomalous, s.breached
    worse = {**now, "retrieval_top_score_p50": 0.4, "cache_hit_ratio": 0.9}  # quality down, cache up (good)
    s2 = d.score(T0, dict(worse), w, {})
    assert s2.breached == ["retrieval_top_score_p50"]
    assert ranked(s2)[0] == "retrieval_top_score_p50"


def test_persistence_needs_three_minutes_and_resets() -> None:
    d = detector()
    w = window()
    bad = {**normal(random.Random(3)), "error_ratio": 0.4}
    good = normal(random.Random(4))
    results = [d.update_run(d.score(T0 + timedelta(minutes=i), dict(bad), w, {})) for i in range(PERSIST_MIN)]
    assert results == [False] * (PERSIST_MIN - 1) + [True]
    assert not d.update_run(d.score(T0, dict(good), w, {}))
    assert not d.update_run(d.score(T0, dict(bad), w, {}))  # the run starts again


def test_payload_ranks_top_signals_and_fingerprints_the_start() -> None:
    d = detector()
    w = window()
    bad = {**normal(random.Random(5)), "error_ratio": 0.5, "p95_chat": 9.0}
    s = d.score(T0, dict(bad), w, {})
    d.update_run(s)
    for i in range(1, PERSIST_MIN):
        s = d.score(T0 + timedelta(minutes=i), dict(bad), w, {})
        d.update_run(s)
    body = d.payload(s)
    assert (
        body.fingerprint == "anomaly:error_ratio:20261205T1000"
        or body.fingerprint == "anomaly:p95_chat:20261205T1000"
    )
    assert len(body.signals) <= 5 and body.detector_version == "baseline-only"
    assert body.signals[0].name in ("error_ratio", "p95_chat")


def test_forest_trains_and_scores_outliers_higher() -> None:
    rows_raw = window(800, seed=2)
    by = {n: s for n in NAMES if (s := stats([v[n] for _, v in rows_raw])) is not None}
    scaler = Scaler.from_stats(by)
    rows = [features(NAMES, dict(v), {}, ts, scaler) for ts, v in rows_raw]
    model, metrics = train("2026-12-05-1", rows, scaler, NAMES)
    assert metrics["rows"] == 800
    normal_row = features(NAMES, dict(normal(random.Random(11))), {}, T0, scaler)
    odd = {**normal(random.Random(11)), "error_ratio": 0.6, "p95_chat": 12.0, "req_rate": 0.01}
    odd_row = features(NAMES, dict(odd), {}, T0, scaler)
    assert model.score(odd_row) > model.threshold > 0
    assert model.score(odd_row) > model.score(normal_row)
    again = ForestModel.loads(model.dumps())
    assert again.version == "2026-12-05-1" and again.score(odd_row) == pytest.approx(model.score(odd_row))
    with pytest.raises(TypeError):
        ForestModel.loads(__import__("pickle").dumps({"not": "a model"}))


def test_features_handle_missing_values_and_time() -> None:
    scaler = Scaler({"a": 1.0}, {"a": 2.0})
    row = features(("a",), {"a": None}, {"a": 1.0}, T0, scaler)
    assert row[:2] == [0.0, 0.0] and len(row) == 4
    row2 = features(("a",), {"a": 5.0}, {"a": 1.0}, T0, scaler)
    assert row2[:2] == [2.0, 2.0]


def test_clean_minutes_drop_incident_windows_and_no_traffic() -> None:
    minutes = {
        T0: {"req_rate": 1.0},
        T0 + timedelta(minutes=1): {"req_rate": 0.0},
        T0 + timedelta(minutes=2): {"error_ratio": 0.1},
        T0 + timedelta(minutes=30): {"req_rate": 1.0},
        T0 + timedelta(minutes=60): {"req_rate": 1.0},
    }
    windows = [(T0 + timedelta(minutes=25), T0 + timedelta(minutes=40))]
    kept = [ts for ts, _ in history.clean(minutes, windows)]
    assert kept == [T0, T0 + timedelta(minutes=60)]
    assert history.minute(T0 + timedelta(seconds=59, microseconds=5)) == T0


def test_retrain_schedule() -> None:
    d = detector()
    assert d.due_for_retrain(T0.replace(hour=3))
    d._last_retrain_day = "2026-12-05"  # pyright: ignore[reportPrivateUsage]
    assert not d.due_for_retrain(T0.replace(hour=3, minute=30))
    assert not d.due_for_retrain(T0.replace(hour=4))
