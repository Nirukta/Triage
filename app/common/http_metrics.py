"""`http_server_request_duration_seconds` with the spec's labels (section 12).

FastAPI auto-instrumentation records spans; this middleware records the histogram so it carries
`service`, `http_route` (the route template, never the raw path), `http_request_method` and
`http_response_status_code`.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from fastapi import Request, Response

from app.common.logging import get_logger
from app.common.metrics import METRICS

log = get_logger(__name__)


def service_for(path: str) -> str:
    if path.startswith("/quill/api"):
        return "quill-api"
    if path.startswith("/quill/ops"):
        return "quill-ops"
    if path.startswith("/api"):
        return "triage-api"
    return "web"


async def http_metrics_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    except Exception as exc:
        log.error("request_failed", exception_type=type(exc).__name__, message=str(exc)[:300])
        raise
    finally:
        route = request.scope.get("route")
        template = getattr(route, "path", None) or "unmatched"
        if template == "/{path:path}":
            template = "static"
        METRICS.record(
            "http_server_request_duration",
            time.perf_counter() - started,
            service=service_for(request.url.path),
            http_route=template,
            http_request_method=request.method,
            http_response_status_code=status,
        )
