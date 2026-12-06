"""Grafana alert poller (spec section 12): no public webhook; catches up after restarts.

Every 30 s: `GET $GRAFANA_API_URL/api/alertmanager/grafana/api/v2/alerts?active=true&silenced=false
&inhibited=false` with the read-only `GRAFANA_ALERTS_TOKEN`; alerts new by fingerprint + startsAt
go to the intake. Alerts whose `startsAt` is more than 15 min old when first seen are stored as
stale and not investigated. On errors: back off to 2 min and count `triage_alert_poll_errors_total`.

Only alerts carrying the label `triage="true"` (set on every rule in `infra/grafana/alerts/`) are
taken: a Grafana Cloud stack also fires its own stock alerts, which are not this app's incidents.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

import httpx
from pydantic import ValidationError

from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.common.tasks import sleep_or_stop
from app.triage.api.alerts.intake import AlertIn, AlertIntake, normalise_grafana

log = get_logger(__name__)

POLL_S = 30.0
BACKOFF_S = 120.0
ALERTS_PATH = "/api/alertmanager/grafana/api/v2/alerts"
IGNORED_ALERTS = frozenset({"DatasourceNoData", "DatasourceError"})
OWN_LABEL = ("triage", "true")


def is_ours(labels: dict[str, str]) -> bool:
    key, value = OWN_LABEL
    return labels.get(key) == value and labels.get("alertname") not in IGNORED_ALERTS


class AlertPoller:
    def __init__(
        self,
        intake: AlertIntake,
        api_url: str | None,
        token: str | None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._intake = intake
        self._api_url = (api_url or "").rstrip("/")
        self._token = token
        self._http = http
        self._seen: set[tuple[str, str]] = set()

    @property
    def configured(self) -> bool:
        return bool(self._api_url and self._token)

    async def fetch(self) -> list[dict[str, Any]]:
        params = {"active": "true", "silenced": "false", "inhibited": "false"}
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        url = self._api_url + ALERTS_PATH
        if self._http is not None:
            resp = await self._http.get(url, params=params, headers=headers, timeout=20)
        else:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.get(url, params=params, headers=headers)
        resp.raise_for_status()
        body = resp.json()
        return list(cast(list[Any], body)) if isinstance(body, list) else []

    async def poll_once(self) -> dict[str, int]:
        counts = {"new": 0, "joined": 0, "duplicate": 0, "stale": 0, "skipped": 0}
        for raw in await self.fetch():
            try:
                alert = AlertIn.model_validate(raw)
            except ValidationError:
                counts["skipped"] += 1
                continue
            if not is_ours(alert.labels):
                counts["skipped"] += 1
                continue
            key = (alert.fingerprint, alert.startsAt.isoformat())
            if key in self._seen:
                continue
            result = await self._intake.submit(normalise_grafana(alert), first_seen_by_poller=True)
            self._seen.add(key)
            counts[result.action] += 1
        if len(self._seen) > 10_000:
            self._seen.clear()  # the database unique index still dedupes
        return counts

    async def run(self, stop: asyncio.Event) -> None:
        if not self.configured:
            log.info("alert_poller_disabled", reason="GRAFANA_API_URL or GRAFANA_ALERTS_TOKEN not set")
            return
        delay = POLL_S
        while True:
            try:
                counts = await self.poll_once()
                if counts["new"] or counts["joined"]:
                    log.info("alerts_polled", **counts)
                delay = POLL_S
            except Exception as exc:
                METRICS.add("triage_alert_poll_errors")
                log.warning("alert_poll_failed", error_type=type(exc).__name__)
                delay = BACKOFF_S
            if await sleep_or_stop(stop, delay):
                return
