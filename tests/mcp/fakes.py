"""Fakes shared by the MCP tests: an in-memory evidence store and recorded-style API payloads."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
from pydantic import SecretStr

from app.mcp.telemetry.clients.grafana import TelemetrySourceSettings
from app.mcp.toolkit import EvidenceStore

T0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)


class MemoryEvidence:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def store(self, **kw: Any) -> str:
        kw["id"] = f"ev_{len(self.rows) + 1}"
        self.rows.append(kw)
        return str(kw["id"])


def evidence() -> tuple[EvidenceStore, MemoryEvidence]:
    mem = MemoryEvidence()
    return cast(EvidenceStore, mem), mem


def sources() -> TelemetrySourceSettings:
    return TelemetrySourceSettings(
        grafana_prom_url="https://prom.test/api/prom",
        grafana_prom_user="1",
        grafana_loki_url="https://loki.test",
        grafana_loki_user="2",
        grafana_tempo_url="https://tempo.test/tempo",
        grafana_tempo_user="3",
        grafana_read_token=SecretStr("glc_test"),
    )


def matrix(labels: dict[str, str], start: datetime, values: list[float], step_s: int = 60) -> dict[str, Any]:
    return {
        "metric": labels,
        "values": [
            [(start + timedelta(seconds=i * step_s)).timestamp(), str(v)] for i, v in enumerate(values)
        ],
    }


def prom_response(series: list[dict[str, Any]]) -> dict[str, Any]:
    return {"status": "success", "data": {"resultType": "matrix", "result": series}}


def json_transport(handler: Any) -> httpx.MockTransport:
    def h(request: httpx.Request) -> httpx.Response:
        body = handler(request)
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, content=json.dumps(body), headers={"content-type": "application/json"})

    return httpx.MockTransport(h)
