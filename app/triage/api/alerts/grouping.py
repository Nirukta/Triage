"""Grouping rules: which open incident (if any) a new alert joins (spec sections 7 and 12).

1. An alert joins the newest active incident opened in the last 60 minutes that already holds
   an alert with the same name, or that is for the same service.
2. Storm guard (red-team R7): if 3 or more incidents were opened in the last 10 minutes, a new
   alert joins the newest active incident instead of opening another one.
3. Otherwise a new incident is opened.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

GROUP_WINDOW = timedelta(minutes=60)
STORM_WINDOW = timedelta(minutes=10)
STORM_MAX_NEW = 3


@dataclass(frozen=True)
class GroupDecision:
    incident_id: str | None  # None = open a new incident
    reason: str


def choose_incident(
    alert_name: str,
    service: str | None,
    now: datetime,
    open_incidents: list[dict[str, Any]],
    opened_recently: int,
) -> GroupDecision:
    recent = [i for i in open_incidents if now - i["opened_at"] <= GROUP_WINDOW]
    recent.sort(key=lambda i: i["opened_at"], reverse=True)
    for incident in recent:
        if alert_name in incident["alert_names"]:
            return GroupDecision(incident["id"], "same_alertname")
    for incident in recent:
        if service and incident["service"] == service:
            return GroupDecision(incident["id"], "same_service")
    if opened_recently >= STORM_MAX_NEW and recent:
        return GroupDecision(recent[0]["id"], "storm_guard")
    return GroupDecision(None, "new")
