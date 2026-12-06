"""Rate limiter window arithmetic (the counter itself is exercised by integration tests)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.quill.ratelimit import retry_after_s, window_end


def test_windows_align_to_the_hour() -> None:
    now = datetime(2026, 12, 3, 10, 17, 5, tzinfo=UTC)
    assert window_end(now, timedelta(hours=1)) == datetime(2026, 12, 3, 11, 0, tzinfo=UTC)
    assert window_end(now, timedelta(days=1)) == datetime(2026, 12, 4, 0, 0, tzinfo=UTC)


def test_retry_after_is_positive_and_rounded_up() -> None:
    now = datetime(2026, 12, 3, 10, 59, 59, 500_000, tzinfo=UTC)
    assert retry_after_s(datetime(2026, 12, 3, 11, 0, tzinfo=UTC), now) == 1
    assert retry_after_s(now - timedelta(seconds=5), now) == 1
