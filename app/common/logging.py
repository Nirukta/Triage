"""structlog JSON logging.

Every line carries `ts`, `level`, `service`, `event`, `trace_id`, `span_id`, `deploy_sha`
(spec section 12). Values under secret-looking keys are replaced with `[REDACTED:key]`.
Never log secrets, document text or full prompts.
"""

from __future__ import annotations

import logging
from collections.abc import MutableMapping
from typing import Any

import structlog
from opentelemetry import trace

_SECRET_KEY_PARTS = ("password", "secret", "token", "api_key", "apikey", "authorization", "cookie")


def _add_trace_context(_logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> Any:
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
    else:
        event_dict.setdefault("trace_id", None)
        event_dict.setdefault("span_id", None)
    return event_dict


def _redact_secret_keys(_logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> Any:
    for key in list(event_dict.keys()):
        lowered = key.lower()
        if any(part in lowered for part in _SECRET_KEY_PARTS):
            event_dict[key] = f"[REDACTED:{key}]"
    return event_dict


def configure_logging(service: str, deploy_sha: str = "dev", level: str = "INFO") -> None:
    """Configure structlog for JSON output to stdout. Call once at process start."""

    def add_service(_logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> Any:
        event_dict["service"] = service
        event_dict["deploy_sha"] = deploy_sha
        return event_dict

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="ts"),
            add_service,
            _add_trace_context,
            _redact_secret_keys,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level.upper()]),
        # No fixed file: each logger resolves sys.stdout when created, so redirects keep working.
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> Any:
    return structlog.get_logger(name)
