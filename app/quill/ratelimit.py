"""Fixed-window rate limits in `public.rate_counters` (no Redis on the free tier).

Quill per user: 30 questions/hour and 200k tokens/day; demo visitors 20 questions/day
(spec section 7). Exceeding a limit raises `RateLimited` (429 with `Retry-After`).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.common.errors import RateLimited

_HIT = text(
    """
    INSERT INTO rate_counters (key, count, window_end) VALUES (:key, :inc, :window_end)
    ON CONFLICT (key) DO UPDATE SET
      count = CASE WHEN rate_counters.window_end <= now() THEN :inc ELSE rate_counters.count + :inc END,
      window_end = CASE WHEN rate_counters.window_end <= now() THEN :window_end ELSE rate_counters.window_end END
    RETURNING count, window_end
    """
)
_PEEK = text("SELECT count, window_end FROM rate_counters WHERE key = :key AND window_end > now()")


def window_end(now: datetime, window: timedelta) -> datetime:
    """End of the fixed window containing `now` (windows aligned to the epoch)."""
    seconds = int(window.total_seconds())
    epoch = int(now.timestamp())
    return datetime.fromtimestamp((epoch // seconds + 1) * seconds, UTC)


def retry_after_s(end: datetime, now: datetime) -> int:
    return max(1, math.ceil((end - now).total_seconds()))


async def hit(
    conn: AsyncConnection,
    key: str,
    limit: int,
    window: timedelta,
    *,
    inc: int = 1,
    now: datetime | None = None,
) -> int:
    """Count `inc` against `key`; raise RateLimited when the count goes over `limit`."""
    now = now or datetime.now(UTC)
    end = window_end(now, window)
    row = (await conn.execute(_HIT, {"key": key, "inc": inc, "window_end": end})).one()
    count, current_end = int(row[0]), row[1]
    if count > limit:
        raise RateLimited(
            "Rate limit reached; try again later",
            retry_after_s(current_end, now),
            {"limit": limit, "window_s": int(window.total_seconds())},
        )
    return count


async def check(conn: AsyncConnection, key: str, limit: int, *, now: datetime | None = None) -> None:
    """Raise RateLimited if `key` is already at or over `limit` (without counting)."""
    now = now or datetime.now(UTC)
    row = (await conn.execute(_PEEK, {"key": key})).first()
    if row is not None and int(row[0]) >= limit:
        raise RateLimited("Rate limit reached; try again later", retry_after_s(row[1], now), {"limit": limit})
