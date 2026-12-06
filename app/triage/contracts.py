"""The executor's interface (spec sections 7 and 10), shared by the agents and the executor.

Agents, MCP servers and the Slack bot may import this module but never `app.triage.executor`
(SEC-02). `app/wiring.py` hands the real executor to the graph as an `ExecutorPort`.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field


class ActionName(StrEnum):
    rollback_deploy = "rollback_deploy"
    revert_config = "revert_config"
    restart_service = "restart_service"
    toggle_flag = "toggle_flag"
    switch_llm_fallback = "switch_llm_fallback"
    flush_cache = "flush_cache"
    pause_ingestion = "pause_ingestion"
    quarantine_document = "quarantine_document"
    reindex_documents = "reindex_documents"


class CheckResult(BaseModel):
    """`/exec/check` → `{allowed, reasons[]}`; `details` explains each reason code."""

    allowed: bool
    reasons: list[str] = Field(default_factory=list)
    details: dict[str, str] = Field(default_factory=dict)


class ActionResult(BaseModel):
    status: Literal["succeeded", "failed"]
    details: dict[str, Any]
    started_at: datetime
    finished_at: datetime
    dry_run: bool = False


class ExecutorPort(Protocol):
    async def check(self, incident_id: str, action: str, params: dict[str, Any]) -> CheckResult: ...

    async def run(self, proposal_id: str, proposal_hash: str, approval_id: str) -> ActionResult: ...

    async def health(self) -> dict[str, Any]: ...


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def proposal_hash(incident_id: str, action: str, params: dict[str, Any]) -> str:
    """`sha256(canonical_json({incident_id, action, params}))` (spec section 10)."""
    return hashlib.sha256(
        canonical_json({"incident_id": incident_id, "action": action, "params": params}).encode()
    ).hexdigest()
