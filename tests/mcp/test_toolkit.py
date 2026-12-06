"""Caps, window clipping, errors-as-data, caching, redaction before storage, A4 raw summaries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.mcp.toolkit import (
    RAW_SUMMARY_MAX_CHARS,
    Outcome,
    ToolFailure,
    ToolRuntime,
    cap_json,
    clip_window,
    normalise_args,
)
from tests.mcp.fakes import evidence


def test_window_clipped_to_six_hours() -> None:
    notes: list[str] = []
    end = datetime.now(UTC) - timedelta(minutes=1)
    s, e = clip_window(end - timedelta(hours=10), end, notes)
    assert e - s == timedelta(hours=6)
    assert notes == ["window clipped to 6h"]


def test_window_end_in_future_is_now_and_bad_order_is_bad_query() -> None:
    notes: list[str] = []
    now = datetime.now(UTC)
    _, e = clip_window(now - timedelta(minutes=5), now + timedelta(hours=1), notes)
    assert e <= datetime.now(UTC)
    with pytest.raises(ToolFailure) as exc:
        clip_window(now, now - timedelta(minutes=1), notes)
    assert exc.value.code == "bad_query"
    with pytest.raises(ToolFailure):
        clip_window("yesterday", now, notes)


def test_normalised_args_ignore_whitespace_and_seconds() -> None:
    a = normalise_args({"q": " up ", "start": datetime(2026, 1, 1, 10, 0, 5, tzinfo=UTC)})
    b = normalise_args({"start": datetime(2026, 1, 1, 10, 0, 40, tzinfo=UTC), "q": "up"})
    assert a == b


def test_cap_json_limits_size() -> None:
    value, truncated = cap_json({"x": "a" * 100_000})
    assert truncated
    assert len(str(value)) < 70_000


async def test_errors_are_data_and_not_cached() -> None:
    store, mem = evidence()
    rt = ToolRuntime(store, "inc1")
    calls = 0

    async def failing(notes: list[str]) -> Outcome:
        nonlocal calls
        calls += 1
        raise ToolFailure("too_broad", "narrow it")

    r1 = await rt.run("query_logs", "logs", {"a": 1}, failing)
    await rt.run("query_logs", "logs", {"a": 1}, failing)
    assert r1["error"] == {"code": "too_broad", "hint": "narrow it"}
    assert r1["evidence_id"] is None
    assert calls == 2
    assert mem.rows == []


async def test_unexpected_exceptions_become_upstream_error_and_timeouts_query_timeout() -> None:
    store, _ = evidence()
    rt = ToolRuntime(store, "inc1")

    async def boom(notes: list[str]) -> Outcome:
        raise ValueError("token=supersecretvalue123 broke")

    async def slow(notes: list[str]) -> Outcome:
        raise TimeoutError

    r = await rt.run("t", "logs", {}, boom)
    assert r["error"]["code"] == "upstream_error"
    assert "supersecretvalue123" not in r["error"]["hint"]
    assert (await rt.run("t2", "logs", {}, slow))["error"]["code"] == "query_timeout"


async def test_success_is_stored_redacted_and_cached_with_same_evidence_id() -> None:
    store, mem = evidence()
    rt = ToolRuntime(store, "inc1")

    async def ok(notes: list[str]) -> Outcome:
        notes.append("window clipped to 6h")
        return Outcome(
            summary={"line": "password=hunter2hunter2"},
            full={"lines": ["user bob@example.com failed"]},
            finding="1 line",
        )

    r1 = await rt.run("query_logs", "logs", {"q": "x"}, ok)
    r2 = await rt.run("query_logs", "logs", {"q": " x "}, ok)
    assert r1 == r2
    assert r1["evidence_id"] == "ev_1"
    assert r1["notes"] == ["window clipped to 6h"]
    assert "hunter2" not in str(r1["summary"])
    assert len(mem.rows) == 1
    # the store gets the raw value and redacts inside store(); the summary passed is already redacted
    assert "hunter2" not in str(mem.rows[0]["summary"])


async def test_summarise_disabled_returns_raw_result_truncated() -> None:
    store, _ = evidence()
    rt = ToolRuntime(store, "inc1", summarise=False)

    async def ok(notes: list[str]) -> Outcome:
        return Outcome(summary={"short": True}, full={"lines": ["word " * 20_000]}, finding="big")

    r = await rt.run("query_logs", "logs", {}, ok)
    assert "raw" in r["summary"]
    assert len(r["summary"]["raw"]) == RAW_SUMMARY_MAX_CHARS
