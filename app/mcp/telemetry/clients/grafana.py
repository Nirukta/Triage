"""Read-only HTTP clients for Grafana Cloud's Prometheus, Loki and Tempo APIs.

All three use basic auth (`<stack user id>`, `GRAFANA_READ_TOKEN`) and a 20 s timeout. They return
plain decoded JSON; summarising happens in `app.mcp.telemetry.summarise`. Errors become
`ToolFailure`s so the tool layer can return them as data.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.common.settings import settings_config
from app.mcp.toolkit import UPSTREAM_TIMEOUT_S, ToolFailure


class TelemetrySourceSettings(BaseSettings):
    model_config = settings_config()

    grafana_prom_url: str | None = None
    grafana_prom_user: str | None = None
    grafana_loki_url: str | None = None
    grafana_loki_user: str | None = None
    grafana_tempo_url: str | None = None
    grafana_tempo_user: str | None = None
    grafana_read_token: SecretStr | None = None
    grafana_api_url: str | None = None
    summarise_enabled: bool = True


class _Source:
    def __init__(
        self,
        base: str | None,
        user: str | None,
        token: SecretStr | None,
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        self.base = (base or "").rstrip("/")
        self._auth = (user or "", token.get_secret_value()) if token else None
        self._transport = transport

    @property
    def configured(self) -> bool:
        return bool(self.base and self._auth)

    async def get(
        self, path: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> Any:
        if not self.configured:
            raise ToolFailure("upstream_error", "this telemetry source is not configured")
        async with httpx.AsyncClient(
            base_url=self.base, auth=self._auth, timeout=UPSTREAM_TIMEOUT_S, transport=self._transport
        ) as http:
            try:
                resp = await http.get(path, params=params, headers=headers)
            except httpx.TimeoutException as exc:
                raise TimeoutError from exc
            except httpx.HTTPError as exc:
                raise ToolFailure(
                    "upstream_error", f"{type(exc).__name__} talking to the telemetry store"
                ) from exc
        if resp.status_code == 404:
            raise ToolFailure("not_found", "not found in the telemetry store")
        if resp.status_code == 400:
            raise ToolFailure("bad_query", _error_text(resp))
        if resp.status_code == 422:
            raise ToolFailure("bad_query", _error_text(resp))
        if resp.status_code >= 400:
            raise ToolFailure("upstream_error", f"HTTP {resp.status_code}: {_error_text(resp)}")
        return resp.json()


def _error_text(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            return str(body.get("error") or body.get("message") or body)[:300]  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    except ValueError:
        pass
    return resp.text[:300]


def _ts(value: datetime) -> float:
    return value.timestamp()


class Prometheus:
    def __init__(
        self, settings: TelemetrySourceSettings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._src = _Source(
            settings.grafana_prom_url, settings.grafana_prom_user, settings.grafana_read_token, transport
        )

    async def query_range(
        self, promql: str, start: datetime, end: datetime, step_s: int
    ) -> list[dict[str, Any]]:
        """`[{metric: {labels}, values: [[ts, "value"], ...]}]`."""
        body = await self._src.get(
            "/api/v1/query_range",
            {"query": promql, "start": _ts(start), "end": _ts(end), "step": max(step_s, 15)},
        )
        if body.get("status") != "success":
            raise ToolFailure("bad_query", str(body.get("error", "query failed"))[:300])
        data = body.get("data", {})
        if data.get("resultType") != "matrix":
            raise ToolFailure("bad_query", "the query must return a range vector (matrix)")
        return list(data.get("result", []))

    async def query(self, promql: str, at: datetime) -> list[tuple[dict[str, str], float]]:
        """Instant query → `[(labels, value)]` (NaN values kept as NaN)."""
        body = await self._src.get("/api/v1/query", {"query": promql, "time": _ts(at)})
        if body.get("status") != "success":
            raise ToolFailure("bad_query", str(body.get("error", "query failed"))[:300])
        data = body.get("data", {})
        out: list[tuple[dict[str, str], float]] = []
        if data.get("resultType") == "scalar":
            return [({}, float(data["result"][1]))]
        for r in data.get("result", []):
            try:
                out.append((dict(r.get("metric", {})), float(r["value"][1])))
            except (KeyError, TypeError, ValueError):
                continue
        return out


class Loki:
    def __init__(
        self, settings: TelemetrySourceSettings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._src = _Source(
            settings.grafana_loki_url, settings.grafana_loki_user, settings.grafana_read_token, transport
        )

    async def query_range(
        self, logql: str, start: datetime, end: datetime, limit: int
    ) -> list[tuple[int, str, dict[str, str]]]:
        """Newest-first `(ts_ns, line, stream_labels)` up to `limit`."""
        body = await self._src.get(
            "/loki/api/v1/query_range",
            {
                "query": logql,
                "start": str(int(start.timestamp() * 1e9)),
                "end": str(int(end.timestamp() * 1e9)),
                "limit": limit,
                "direction": "backward",
            },
        )
        lines: list[tuple[int, str, dict[str, str]]] = []
        for stream in body.get("data", {}).get("result", []):
            labels = dict(stream.get("stream", {}))
            for ts, line in stream.get("values", []):
                lines.append((int(ts), str(line), labels))
        lines.sort(key=lambda x: x[0], reverse=True)
        return lines[:limit]


class Tempo:
    def __init__(
        self, settings: TelemetrySourceSettings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._src = _Source(
            settings.grafana_tempo_url, settings.grafana_tempo_user, settings.grafana_read_token, transport
        )

    async def search(self, traceql: str, start: datetime, end: datetime, limit: int) -> list[dict[str, Any]]:
        body = await self._src.get(
            "/api/search",
            {
                "q": traceql,
                "start": int(start.timestamp()),
                "end": int(end.timestamp()),
                "limit": limit,
                "spss": 10,
            },
        )
        return list(body.get("traces", []))

    async def trace(self, trace_id: str) -> dict[str, Any]:
        return dict(await self._src.get(f"/api/traces/{trace_id}", headers={"Accept": "application/json"}))
