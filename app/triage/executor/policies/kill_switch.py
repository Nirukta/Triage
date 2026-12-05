"""`kill_switch`: `TRIAGE_ACTIONS_ENABLED` is true AND the settings kill switch is off."""

from __future__ import annotations

from app.triage.executor.policies.context import Failure, PolicyContext


def check(ctx: PolicyContext) -> Failure | None:
    if not ctx.env_actions_enabled:
        return Failure("actions_disabled", "TRIAGE_ACTIONS_ENABLED is false")
    if ctx.settings_kill_switch:
        return Failure("actions_disabled", "the kill switch is on in settings")
    return None
