"""Deterministic budgets (spec section 9, "Budgets").

Token usage comes from the provider's usage fields and is written to the incident after every
LLM call, so a resumed investigation continues from the stored total.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncEngine

from app.triage.api import service
from app.triage.settings import TriageSettings

SPECIALIST_WALL_S = 240
TOOL_TIMEOUT_S = 25.0  # 20 s upstream cap + MCP overhead
MAX_TOOL_CALLS_PER_TURN = 3
VERIFY_POLL_S = 60
VERIFY_MAX_S = 600


@dataclass(frozen=True)
class Budgets:
    tokens: int = 150_000
    rounds: int = 3
    telemetry_calls: int = 12
    changes_calls: int = 10
    single_calls: int = 22
    wall_clock_s: int = 480

    @classmethod
    def from_settings(cls, s: TriageSettings) -> Budgets:
        return cls(
            tokens=s.incident_token_budget,
            rounds=s.max_rounds,
            telemetry_calls=s.telemetry_tool_calls,
            changes_calls=s.changes_tool_calls,
            single_calls=s.single_tool_calls,
            wall_clock_s=s.diagnosis_wall_clock_s,
        )

    def calls_for(self, agent: str) -> int:
        return {"telemetry": self.telemetry_calls, "changes": self.changes_calls}.get(
            agent, self.single_calls
        )


@dataclass
class BudgetTracker:
    """Per-run token and time accounting (one per graph run, seeded from the stored totals)."""

    incident_id: str
    engine: AsyncEngine | None
    budgets: Budgets
    tokens: int = 0
    cost_usd: float = 0.0
    started: float = field(default_factory=time.monotonic)
    diagnosis_elapsed_s: float = 0.0  # carried over from earlier runs of the same incident

    async def add(self, tokens: int, cost_usd: float) -> None:
        self.tokens += tokens
        self.cost_usd += cost_usd
        if self.engine is not None and (tokens or cost_usd):
            async with self.engine.begin() as conn:
                await service.add_usage(conn, self.incident_id, tokens, cost_usd)

    @property
    def tokens_left(self) -> int:
        return self.budgets.tokens - self.tokens

    def elapsed_s(self) -> float:
        return self.diagnosis_elapsed_s + time.monotonic() - self.started

    def exhausted(self) -> str | None:
        """The budget that ran out, if any (tokens or diagnosis wall clock)."""
        if self.tokens >= self.budgets.tokens:
            return "tokens"
        if self.elapsed_s() >= self.budgets.wall_clock_s:
            return "wall_clock"
        return None
