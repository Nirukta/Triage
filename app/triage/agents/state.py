# pyright: reportUnknownVariableType=false
"""Agent models, exactly as spec section 6."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.triage.contracts import ActionName

Category = Literal["deploy", "config", "prompt", "dependency", "infra", "capacity", "code_bug", "security"]
EvidenceSource = Literal[
    "metrics",
    "logs",
    "traces",
    "llm",
    "git",
    "config",
    "flags",
    "migrations",
    "containers",
    "runbook",
    "past_incident",
    "anomaly",
]


class Evidence(BaseModel):
    id: str
    source: EvidenceSource
    tool: str
    query: str
    finding: str
    window: tuple[datetime, datetime] | None = None
    link: str | None = None
    suspicious: bool = False


class Hypothesis(BaseModel):
    id: str
    statement: str
    category: Category
    component: str | None = None  # e.g. "quill-api", "postgres", "llm-provider"
    change_ref: str | None = None  # e.g. "sha:1a2b3c", "config:prompt.chat@8", "container:app-restart"
    status: Literal["open", "supported", "refuted"] = "open"
    confidence: float = Field(ge=0, le=1, default=0.3)
    evidence_ids: list[str] = Field(default_factory=list)


class Task(BaseModel):
    agent: Literal["telemetry", "changes"]
    goal: str
    hypotheses_to_test: list[str]
    window: tuple[datetime, datetime]
    must_check: list[str] = Field(default_factory=list)
    max_tool_calls: int


class HypothesisVerdict(BaseModel):
    hypothesis_id: str
    verdict: Literal["supports", "refutes", "no_signal"]
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)


class EvidenceReport(BaseModel):
    agent: Literal["telemetry", "changes"]
    findings: list[Evidence] = Field(default_factory=list)
    verdicts: list[HypothesisVerdict] = Field(default_factory=list)
    new_hypotheses: list[Hypothesis] = Field(default_factory=list)
    suggested_next_checks: list[str] = Field(default_factory=list)
    suspicious_content: list[str] = Field(default_factory=list)
    tool_calls_used: int = 0


class ProposedAction(BaseModel):
    action: ActionName
    params: dict[str, Any] = Field(default_factory=dict)
    expected_effect: str
    risk: Literal["low", "medium", "high"]
    undo: dict[str, Any] | None = None


class IncidentDecision(BaseModel):
    outcome: Literal["diagnosed", "inconclusive"]
    ranked: list[Hypothesis] = Field(default_factory=list, max_length=3)  # best first
    summary: str
    proposal: ProposedAction | None = None
    no_action_reason: str | None = None


class IncidentState(BaseModel):
    incident_id: str
    alerts: list[dict[str, Any]] = Field(default_factory=list)
    window: tuple[datetime, datetime]
    anomaly_signals: list[dict[str, Any]] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    evidence: dict[str, Evidence] = Field(default_factory=dict)
    reports: list[EvidenceReport] = Field(default_factory=list)
    recalled: list[dict[str, Any]] = Field(default_factory=list)
    round: int = 0
    tokens_used: int = 0
    tool_calls: int = 0
    decision: IncidentDecision | None = None
    proposal_id: str | None = None
    approval: dict[str, Any] | None = None
    action_result: dict[str, Any] | None = None
    verified: Literal["recovered", "not_recovered", "worse"] | None = None
