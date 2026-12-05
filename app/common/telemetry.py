"""OpenTelemetry setup (stub until observability is built).

The observability work replaces this with the full setup from spec section 12: resource attributes
(`service.name`, `service.version` = DEPLOY_SHA, `deployment.environment` = ENV), OTLP/HTTP
export straight to Grafana Cloud's OTLP gateway (no collector) for traces, metrics (60 s) and
logs, the custom sampler, the metric allowlist, and FastAPI/SQLAlchemy/httpx/asyncpg
auto-instrumentation. Call sites already use this function so that work needs no changes elsewhere.
"""

from __future__ import annotations

_configured_service: str | None = None


def setup(service_name: str) -> None:
    """Record the service name; no exporters are configured yet."""
    global _configured_service
    _configured_service = service_name


def configured_service() -> str | None:
    return _configured_service
