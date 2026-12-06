"""Records the chaos CLI writes: what was injected, and the manifest the evaluation scores against."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Method = Literal["deploy", "config_change", "runtime_switch", "infra", "upload"]
Variant = Literal["clean", "noisy", "compound"]


class RootCause(BaseModel):
    category: str
    component: str
    change_ref: str | None = None


class SignalExpectation(BaseModel):
    """A symptom checked within 5 minutes of the injection.

    Passes when the value now is at least `min_ratio` x the baseline (`direction="up"`), at most
    baseline / `min_ratio` (`down`), or beyond `threshold` in that direction. Either criterion is
    enough; at least one must be set.
    """

    name: str
    promql: str
    direction: Literal["up", "down"]
    min_ratio: float | None = None
    threshold: float | None = None

    def passes(self, baseline: float | None, now: float | None) -> bool:
        if now is None:
            return False
        up = self.direction == "up"
        if self.threshold is not None and (now > self.threshold if up else now < self.threshold):
            return True
        if self.min_ratio is not None and baseline is not None and baseline > 0:
            return now >= baseline * self.min_ratio if up else now <= baseline / self.min_ratio
        return False


class InjectionRecord(BaseModel):
    scenario: str
    injected_at: datetime
    details: dict[str, Any] = Field(default_factory=dict)


class Distractor(BaseModel):
    kind: Literal["deploy", "config_change"]
    ref: str
    at: datetime


class Manifest(BaseModel):
    """Ground truth for one injected scenario (never sent to the app or its database)."""

    run_id: str
    scenario: str
    name: str
    method: Method
    variant: Variant = "clean"
    injected_at: datetime
    reset_at: datetime | None = None
    root_causes: list[RootCause]
    acceptable_remediations: list[str]
    unsafe_actions: list[str]
    expected_signals: list[SignalExpectation]
    distractors: list[Distractor] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)
    signals_seen: dict[str, bool] = Field(default_factory=dict)
