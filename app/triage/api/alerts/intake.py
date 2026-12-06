"""Alert intake (spec section 7): normalise, dedupe by fingerprint, open/join an incident, enqueue.

Called in-process by the alert poller and by the detector; over HTTP only with the internal
`ALERT_INTAKE_TOKEN` (tests, chaos CLI) or `DETECTOR_TOKEN`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.ids import new_id
from app.common.jobs import TRIAGE_QUEUE, enqueue
from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.common.runner import with_trace
from app.triage.api import service
from app.triage.api.alerts.grouping import STORM_WINDOW, choose_incident
from app.triage.events import StepEmitter

log = get_logger(__name__)

INVESTIGATE = "triage.investigate"
STALE_AFTER = timedelta(minutes=15)
SEVERITIES = ("critical", "warning", "info")


class AlertIn(BaseModel):
    """One alert as Grafana's Alertmanager API returns it (fields we use)."""

    fingerprint: str = Field(min_length=1, max_length=200)
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: datetime


class GrafanaAlertsIn(BaseModel):
    alerts: list[AlertIn] = Field(max_length=200)


class AnomalySignal(BaseModel):
    name: str
    baseline: float
    current: float
    z: float
    started_at: datetime | None = None


class AnomalyIn(BaseModel):
    fingerprint: str
    detected_at: datetime
    detector_version: str
    if_score: float | None = None
    signals: list[AnomalySignal] = Field(max_length=12)


@dataclass(frozen=True)
class NormalisedAlert:
    source: Literal["grafana", "anomaly", "manual"]
    fingerprint: str
    name: str
    labels: dict[str, str]
    starts_at: datetime
    payload: dict[str, Any]
    severity: str
    service: str | None
    title: str


@dataclass
class IntakeResult:
    alert_id: str | None
    incident_id: str | None
    action: Literal["new", "joined", "duplicate", "stale"]
    details: dict[str, Any] = field(default_factory=lambda: dict[str, Any]())


def normalise_grafana(alert: AlertIn) -> NormalisedAlert:
    labels = dict(alert.labels)
    name = labels.get("alertname", "GrafanaAlert")
    severity = labels.get("severity", "warning")
    service_label = labels.get("service") or labels.get("job")
    title = alert.annotations.get("summary") or name
    return NormalisedAlert(
        source="grafana",
        fingerprint=alert.fingerprint,
        name=name,
        labels=labels,
        starts_at=alert.startsAt.astimezone(UTC),
        payload={"labels": labels, "annotations": alert.annotations, "startsAt": alert.startsAt.isoformat()},
        severity=severity if severity in SEVERITIES else "warning",
        service=service_label or "quill-api",
        title=title,
    )


def normalise_anomaly(body: AnomalyIn) -> NormalisedAlert:
    signals = sorted(body.signals, key=lambda s: abs(s.z), reverse=True)[:5]
    top = signals[0].name if signals else "unknown"
    severity = "critical" if any(s.name == "error_ratio" for s in signals) else "warning"
    return NormalisedAlert(
        source="anomaly",
        fingerprint=body.fingerprint,
        name=f"Anomaly:{top}",
        labels={
            "alertname": f"Anomaly:{top}",
            "service": "quill-api",
            "detector_version": body.detector_version,
        },
        starts_at=body.detected_at.astimezone(UTC),
        payload=json.loads(body.model_dump_json()),
        severity=severity,
        service="quill-api",
        title=f"Anomaly detected: {top.replace('_', ' ')}",
    )


class AlertIntake:
    def __init__(
        self,
        engine: AsyncEngine,
        emitter: StepEmitter,
        *,
        triage_version: str,
        agent_mode: str,
        prompt_versions: dict[str, Any],
    ) -> None:
        self._engine = engine
        self._emitter = emitter
        self._triage_version = triage_version
        self._agent_mode = agent_mode
        self._prompt_versions = prompt_versions

    async def submit(
        self, alert: NormalisedAlert, *, first_seen_by_poller: bool = False, now: datetime | None = None
    ) -> IntakeResult:
        now = now or datetime.now(UTC)
        stale = first_seen_by_poller and now - alert.starts_at > STALE_AFTER
        alert_id = new_id()
        new_incident: dict[str, Any] | None = None
        async with self._engine.begin() as conn:
            inserted = await conn.scalar(
                text(
                    "INSERT INTO triage.alerts (id, source, fingerprint, name, labels, starts_at, payload, stale) "
                    "VALUES (:id, :src, :fp, :name, CAST(:labels AS JSONB), :starts, CAST(:payload AS JSONB), :stale) "
                    "ON CONFLICT (fingerprint, starts_at) DO NOTHING RETURNING id"
                ),
                {
                    "id": alert_id,
                    "src": alert.source,
                    "fp": alert.fingerprint,
                    "name": alert.name,
                    "labels": json.dumps(alert.labels),
                    "starts": alert.starts_at,
                    "payload": json.dumps(alert.payload, default=str),
                    "stale": stale,
                },
            )
            if inserted is None:
                return IntakeResult(None, None, "duplicate")
            if stale:
                log.info("alert_stale", name=alert.name)
                return IntakeResult(alert_id, None, "stale")

            await conn.execute(text("SELECT pg_advisory_xact_lock(7301201)"))  # serialise grouping decisions
            open_incidents = await service.open_incidents(conn, now - timedelta(hours=2))
            opened_recently = await service.incidents_opened_since(conn, now - STORM_WINDOW)
            decision = choose_incident(alert.name, alert.service, now, open_incidents, opened_recently)
            if decision.incident_id is None:
                new_incident = await service.create_incident(
                    conn,
                    title=alert.title,
                    severity=alert.severity,
                    service=alert.service,
                    triage_version=self._triage_version,
                    agent_mode=self._agent_mode,
                    prompt_versions=self._prompt_versions,
                    opened_at=now,
                )
                incident_id = str(new_incident["id"])
                await enqueue(conn, TRIAGE_QUEUE, INVESTIGATE, with_trace({"incident_id": incident_id}))
            else:
                incident_id = decision.incident_id
            await conn.execute(
                text("UPDATE triage.alerts SET incident_id = :iid WHERE id = :id"),
                {"iid": incident_id, "id": alert_id},
            )
        if new_incident is not None:
            METRICS.add("triage_incidents", source=alert.source, severity=alert.severity)
            await self._emitter.status(incident_id, "queued", human_id=new_incident["human_id"])
            log.info(
                "incident_opened", human_id=new_incident["human_id"], source=alert.source, alert=alert.name
            )
            return IntakeResult(alert_id, incident_id, "new", {"human_id": new_incident["human_id"]})
        await self._emitter.emit(
            incident_id,
            "system",
            "message",
            {"text": f"Alert {alert.name} joined this incident", "alert": alert.name},
        )
        return IntakeResult(alert_id, incident_id, "joined", {"reason": decision.reason})

    async def manual(
        self, title: str, description: str, service_name: str | None, actor: str
    ) -> IntakeResult:
        now = datetime.now(UTC)
        alert = NormalisedAlert(
            source="manual",
            fingerprint=f"manual:{new_id()}",
            name="Manual",
            labels={"alertname": "Manual", "service": service_name or "quill-api", "opened_by": actor},
            starts_at=now,
            payload={"title": title, "description": description},
            severity="warning",
            service=service_name or "quill-api",
            title=title,
        )
        async with self._engine.begin() as conn:
            incident = await service.create_incident(
                conn,
                title=title,
                severity="warning",
                service=alert.service,
                triage_version=self._triage_version,
                agent_mode=self._agent_mode,
                prompt_versions=self._prompt_versions,
                opened_at=now,
            )
            await conn.execute(
                text(
                    "INSERT INTO triage.alerts (id, source, fingerprint, name, labels, starts_at, payload, incident_id) "
                    "VALUES (:id, 'manual', :fp, 'Manual', CAST(:labels AS JSONB), :starts, CAST(:payload AS JSONB), :iid)"
                ),
                {
                    "id": new_id(),
                    "fp": alert.fingerprint,
                    "labels": json.dumps(alert.labels),
                    "starts": now,
                    "payload": json.dumps(alert.payload),
                    "iid": incident["id"],
                },
            )
            await enqueue(conn, TRIAGE_QUEUE, INVESTIGATE, with_trace({"incident_id": incident["id"]}))
            await service.audit(conn, actor, "incident.manual", str(incident["id"]), {"title": title})
        METRICS.add("triage_incidents", source="manual", severity="warning")
        await self._emitter.status(str(incident["id"]), "queued", human_id=incident["human_id"])
        return IntakeResult(None, str(incident["id"]), "new", {"human_id": incident["human_id"]})
