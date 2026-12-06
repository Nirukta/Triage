"""`single_flight`: no other proposal for this incident is awaiting approval."""

from __future__ import annotations

from app.triage.executor.policies.context import Failure, PolicyContext


def check(ctx: PolicyContext) -> Failure | None:
    others = [p for p in ctx.pending_proposals if p != ctx.exclude_proposal_id]
    if others:
        return Failure("pending_exists", f"proposal {others[0]} is already awaiting approval")
    return None
