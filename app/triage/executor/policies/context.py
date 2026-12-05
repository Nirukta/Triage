"""The snapshot every policy reads. The executor loads it from the database; policies stay pure."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class HypothesisView:
    id: str
    statement: str
    category: str
    status: str
    confidence: float
    evidence_ids: tuple[str, ...]
    change_ref: str | None = None


@dataclass(frozen=True)
class DeployView:
    sha: str
    at: datetime
    alembic_head: str | None = None


@dataclass(frozen=True)
class Failure:
    code: str
    detail: str


@dataclass(frozen=True)
class PolicyContext:
    incident_id: str
    action: str
    params: dict[str, Any]
    now: datetime
    env_actions_enabled: bool
    settings_kill_switch: bool  # True = actions are switched off in the settings table
    hypotheses: tuple[HypothesisView, ...] = ()
    evidence_sources: dict[str, str] = field(default_factory=lambda: dict[str, str]())
    executed_at: tuple[datetime, ...] = ()  # real (not dry-run) executions, any incident
    pending_proposals: tuple[str, ...] = ()  # this incident's awaiting_approval proposal IDs
    exclude_proposal_id: str | None = None  # the proposal being executed
    deploys: tuple[DeployView, ...] = ()  # oldest first; the last one is current
    deploy_ok: dict[str, bool] = field(default_factory=lambda: dict[str, bool]())  # sha → deploy succeeded
    config_versions: dict[str, tuple[int, ...]] = field(default_factory=lambda: dict[str, tuple[int, ...]]())
    config_active: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    config_keys: frozenset[str] = frozenset()
    document_exists: bool | None = None  # for quarantine_document; None when not looked up


_HEX = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{7,40}(?![0-9A-Za-z])")


def sha_matches(ref: str | None, sha: str) -> bool:
    """`ref` names `sha` when a hex word in it (7+ characters) and `sha` share a prefix."""
    if not ref:
        return False
    b = sha.strip().lower()
    for word in _HEX.findall(ref):
        a = word.lower()
        n = min(len(a), len(b))
        if n >= 7 and a[:n] == b[:n]:
            return True
    return False
