# pyright: reportUnknownVariableType=false
"""Structured outputs of the LLM roles that are not spec section 6 models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.triage.agents.state import Evidence, Hypothesis


class TaskSpec(BaseModel):
    """A task as the planner writes it; the graph adds the window and tool budget."""

    agent: Literal["telemetry", "changes"]
    goal: str
    hypotheses_to_test: list[str] = Field(default_factory=list)
    must_check: list[str] = Field(default_factory=list)


class PlanOutput(BaseModel):
    thought: str = ""
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=6)
    tasks: list[TaskSpec] = Field(default_factory=list, max_length=2)


class AssessOutput(BaseModel):
    thought: str = ""
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=8)


class ValidatorItem(BaseModel):
    evidence_id: str
    supports: bool
    reason: str = ""


class ValidatorOutput(BaseModel):
    items: list[ValidatorItem] = Field(default_factory=list)


class VerifyOutput(BaseModel):
    verdict: Literal["recovered", "not_recovered", "worse"]
    reason: str = ""
    evidence_ids: list[str] = Field(default_factory=list)


class PostmortemOutput(BaseModel):
    title: str
    markdown: str


class SingleReport(BaseModel):
    thought: str = ""
    findings: list[Evidence] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    suspicious_content: list[str] = Field(default_factory=list)
