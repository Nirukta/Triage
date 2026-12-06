"""Code-level policies (spec section 10). Each is a pure function of a `PolicyContext`."""

from __future__ import annotations

from collections.abc import Callable

from app.triage.contracts import CheckResult
from app.triage.executor.policies import (
    allowlist,
    cooldown,
    daily_limit,
    grounding,
    kill_switch,
    relevance,
    single_flight,
)
from app.triage.executor.policies.context import Failure, PolicyContext

Policy = Callable[[PolicyContext], Failure | None]

POLICIES: tuple[tuple[str, Policy], ...] = (
    ("allowlist", allowlist.check),
    ("kill_switch", kill_switch.check),
    ("grounding", grounding.check),
    ("cooldown", cooldown.check),
    ("daily_limit", daily_limit.check),
    ("relevance", relevance.check),
    ("single_flight", single_flight.check),
)


def evaluate(ctx: PolicyContext) -> CheckResult:
    """Run every policy and return every failing reason (`/exec/check`)."""
    reasons: list[str] = []
    details: dict[str, str] = {}
    for _, policy in POLICIES:
        failure = policy(ctx)
        if failure is not None and failure.code not in details:
            reasons.append(failure.code)
            details[failure.code] = failure.detail
    return CheckResult(allowed=not reasons, reasons=reasons, details=details)
