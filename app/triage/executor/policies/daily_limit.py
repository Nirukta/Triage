"""`daily_limit`: fewer than 10 executed actions in the last 24 hours."""

from __future__ import annotations

from datetime import timedelta

from app.triage.executor.policies.context import Failure, PolicyContext

WINDOW = timedelta(hours=24)
LIMIT = 10


def check(ctx: PolicyContext) -> Failure | None:
    count = sum(1 for t in ctx.executed_at if ctx.now - t < WINDOW)
    if count >= LIMIT:
        return Failure("daily_limit", f"{count} actions ran in the last 24 hours (limit {LIMIT})")
    return None
