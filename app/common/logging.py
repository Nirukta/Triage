"""structlog JSON logging.

Every line carries `ts`, `level`, `service`, `event`, `trace_id`, `span_id`, `deploy_sha`
(spec section 12). Values under secret-looking keys are replaced with `[REDACTED:key]`.
Never log secrets, document text or full prompts.

`service` is the logical service of the module that logged (`quill-api`, `quill-ops`, `triage`,
`loadgen`, `anomaly-detector`), since one process hosts them all. Shared modules (`app.common`: LLM,
database, jobs) log under the service they are working for, set with `service_scope` around each
request and job. Lines go to stdout and, once
`telemetry.setup()` has installed a sink, to the OpenTelemetry log bridge (Loki), with `service`,
`event` and `level` as log attributes so LogQL can filter without parsing.
"""

from __future__ import annotations

import contextlib
import logging
import re
import sys
import threading
from collections.abc import Callable, Generator, MutableMapping
from contextvars import ContextVar
from typing import Any

import structlog
from opentelemetry import trace

_SECRET_KEY_PARTS = ("password", "secret", "token", "api_key", "apikey", "authorization", "cookie")

# Longest prefix wins.
SERVICE_BY_MODULE: tuple[tuple[str, str], ...] = (
    ("app.triage.detector", "anomaly-detector"),
    ("app.quill_ops", "quill-ops"),
    ("app.quill", "quill-api"),
    ("app.loadgen", "loadgen"),
    ("app.triage", "triage"),
    ("app.mcp", "triage"),
)
_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "msg": logging.INFO,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "exception": logging.ERROR,
    "critical": logging.CRITICAL,
    "fatal": logging.CRITICAL,
}
_sink: logging.Handler | None = None
_current_service: ContextVar[str | None] = ContextVar("current_service", default=None)


@contextlib.contextmanager
def service_scope(service: str | None) -> Generator[None]:
    """Work done inside belongs to `service` (tasks started inside inherit it); None changes nothing."""
    if service is None:
        yield
        return
    token = _current_service.set(service)
    try:
        yield
    finally:
        _current_service.reset(token)


def current_service() -> str | None:
    return _current_service.get()


def set_log_sink(handler: logging.Handler | None) -> None:
    """Install (or remove) the handler that ships structlog lines to OpenTelemetry."""
    global _sink
    _sink = handler


def service_for_module(name: str | None, default: str) -> str:
    if name:
        for prefix, service in SERVICE_BY_MODULE:
            if name == prefix or name.startswith(prefix + "."):
                return service
    return _current_service.get() or default


class _DualLogger:
    """Prints each rendered line to stdout and hands it to the OTel sink when one is set."""

    def __init__(self, name: str | None) -> None:
        self.name = name or "app"

    def __getattr__(self, method: str) -> Callable[[str], None]:
        level = _LEVELS.get(method)
        if level is None:
            raise AttributeError(method)

        def emit(message: str, **_: Any) -> None:
            print(message, file=sys.stdout, flush=True)
            sink = _sink
            if sink is not None and level >= sink.level:
                record = logging.LogRecord(self.name, level, "", 0, message, None, None)
                for key, value in getattr(_fields, "value", {}).items():
                    setattr(record, key, value)
                sink.handle(record)

        return emit


_fields = threading.local()  # processors and the write run in one synchronous call per line


def _capture_fields(_logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> Any:
    """Keep the filterable fields for the OTel record (the renderer turns the dict into text)."""
    _fields.value = {
        key: str(event_dict[key])
        for key in ("service", "event", "level", "error_type", "model", "tool")
        if event_dict.get(key) is not None
    }
    return event_dict


def _add_trace_context(_logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> Any:
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
    else:
        event_dict.setdefault("trace_id", None)
        event_dict.setdefault("span_id", None)
    return event_dict


# Token *counts* (tokens_in, max_tokens, token_delta, ...) are not secrets.
_COUNT_KEY = re.compile(r"^(?:max_)?tokens?(?:_[a-z]+)?$|_tokens$")


def _redact_secret_keys(_logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> Any:
    for key in list(event_dict.keys()):
        lowered = key.lower()
        if _COUNT_KEY.search(lowered) and isinstance(event_dict[key], int | float):
            continue
        if any(part in lowered for part in _SECRET_KEY_PARTS):
            event_dict[key] = f"[REDACTED:{key}]"
    return event_dict


def configure_logging(service: str, deploy_sha: str = "dev", level: str = "INFO") -> None:
    """Configure structlog for JSON output to stdout. Call once at process start."""

    def add_service(logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> Any:
        event_dict.setdefault("service", service_for_module(getattr(logger, "name", None), service))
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
            _capture_fields,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level.upper()]),
        # No fixed file: each line resolves sys.stdout when written, so redirects keep working.
        logger_factory=_DualLogger,
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> Any:
    return structlog.get_logger(name)
