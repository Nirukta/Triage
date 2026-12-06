"""Everything Triage's API and jobs need, built once in `app/wiring.py`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.auth.service_tokens import ServiceTokens
from app.common.auth.sessions import SessionCodec
from app.common.settings import ServiceSettings
from app.triage.api.alerts.intake import AlertIntake
from app.triage.approvals import Approvals
from app.triage.events import StepEmitter
from app.triage.settings import TriageSettings


@dataclass
class TriageContext:
    engine: AsyncEngine
    emitter: StepEmitter
    intake: AlertIntake
    approvals: Approvals
    codec: SessionCodec
    tokens: ServiceTokens
    settings: TriageSettings
    service: ServiceSettings
    # Filled in by wiring when those parts exist: integration health, anomaly context, etc.
    integrations: Callable[[], Awaitable[dict[str, Any]]] | None = None
    anomaly_context: Callable[[str], Awaitable[dict[str, Any]]] | None = None
    extra: dict[str, Any] = field(default_factory=lambda: dict[str, Any]())
