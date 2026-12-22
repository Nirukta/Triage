"""Query helpers for one process that hosts several logical services.

Both apps run in one process, so Loki and Tempo see a single `service.name` (`triage`). Which app a
line or span belongs to is its `service` attribute instead (`app/common/logging.py`). Models often
write the service into the stream selector or the resource filter, where it matches nothing, so
those two forms are rewritten.
"""

from __future__ import annotations

import re

ANY_STREAM = '{service_name=~".+"}'
LOGICAL = "quill-api|quill-ops|loadgen|anomaly-detector"
_STREAM = re.compile(rf'^\s*\{{\s*(?:service_name|service)\s*=~?\s*"({LOGICAL})"\s*\}}')
_RESOURCE = re.compile(rf'resource\.service\.name\s*(=~|=)\s*"({LOGICAL})"')

# The lowest severity asked for: "warning" also returns errors.
_ERRORS = "error|critical|fatal"
_SEVERITY = {
    "error": _ERRORS,
    "critical": _ERRORS,
    "fatal": _ERRORS,
    "warning": f"warn|{_ERRORS}",
    "warn": f"warn|{_ERRORS}",
}


def log_query(service: str, logql: str | None) -> str:
    """The caller's LogQL with a logical service moved out of the selector, or all the service's lines."""
    if not logql or not logql.strip():
        return f'{ANY_STREAM} | service="{service}"'
    return _STREAM.sub(lambda m: f'{ANY_STREAM} | service="{m.group(1)}"', logql)


def severity_filter(level: str | None) -> str:
    """The LogQL filter for a minimum severity; empty for info, debug, "None" and unknown words."""
    names = _SEVERITY.get((level or "").strip().lower())
    return f' | severity_text=~"(?i)({names}).*"' if names else ""


def trace_query(traceql: str) -> str:
    return _RESOURCE.sub(r'span.service \1 "\2"', traceql)
