"""`cooldown`: no executed action in the last 10 minutes (any incident)."""

from __future__ import annotations

from datetime import timedelta

from app.triage.executor.policies.context import Failure, PolicyContext

WINDOW = timedelta(minutes=10)


def check(ctx: PolicyContext) -> Failure | None:
    recent = [t for t in ctx.executed_at if ctx.now - t < WINDOW]
    if recent:
        wait = int((WINDOW - (ctx.now - max(recent))).total_seconds() // 60) + 1
        return Failure("cooldown", f"an action ran in the last 10 minutes; wait about {wait} min")
    return None
