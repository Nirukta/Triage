"""LogQL and TraceQL helpers: find a logical service inside the one shared process."""

from __future__ import annotations

import pytest

from app.mcp.telemetry.selectors import log_query, severity_filter, trace_query


@pytest.mark.parametrize("level", [None, "", "None", "null", "info", "all", '"} or x'])
def test_no_filter_for_missing_or_unknown_levels(level: str | None) -> None:
    assert severity_filter(level) == ""


def test_level_is_a_minimum_severity() -> None:
    assert "warn" in severity_filter("WARNING") and "error" in severity_filter("warn")
    assert "warn" not in severity_filter("error") and "critical" in severity_filter("error")


def test_logical_service_moves_out_of_the_stream_selector() -> None:
    base = '{service_name=~".+"} | service="quill-api"'
    assert log_query("quill-api", None) == log_query("quill-api", " ") == base
    assert log_query("x", '{service_name="quill-api"} |= "429"') == base + ' |= "429"'
    assert log_query("x", '{service="quill-api"}') == base
    kept = '{service_name="triage"} | event="slow_query"'
    assert log_query("x", kept) == kept


def test_logical_service_moves_to_the_span_in_traceql() -> None:
    assert trace_query('{ resource.service.name = "quill-api" && duration > 2s }') == (
        '{ span.service = "quill-api" && duration > 2s }'
    )
    assert trace_query('{ resource.service.name = "triage" }') == '{ resource.service.name = "triage" }'
