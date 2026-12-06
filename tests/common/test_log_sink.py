"""structlog lines carry the module's logical service and reach the OTel sink with attributes."""

from __future__ import annotations

import json
import logging

import pytest

from app.common.logging import configure_logging, get_logger, service_for_module, set_log_sink


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_service_mapping() -> None:
    assert service_for_module("app.quill.chat", "x") == "quill-api"
    assert service_for_module("app.quill_ops.store", "x") == "quill-ops"
    assert service_for_module("app.triage.detector.score", "x") == "anomaly-detector"
    assert service_for_module("app.mcp.toolkit", "x") == "triage"
    assert service_for_module("app.common.db", "triage") == "triage"


def test_lines_reach_sink_with_attributes(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("triage", deploy_sha="abc")
    sink = Capture()
    set_log_sink(sink)
    try:
        get_logger("app.quill.chat").warning("llm_rate_limited", model="m", password="x")
        get_logger("app.common.db").debug("ignored_below_sink_level")
    finally:
        set_log_sink(None)
    line = json.loads(capsys.readouterr().out.strip().splitlines()[0])
    assert line["service"] == "quill-api" and line["event"] == "llm_rate_limited"
    assert line["password"] == "[REDACTED:password]"
    [record] = sink.records
    assert record.levelno == logging.WARNING
    assert getattr(record, "service") == "quill-api"  # noqa: B009 - set by the log bridge
    assert getattr(record, "event") == "llm_rate_limited"  # noqa: B009
    assert json.loads(record.getMessage())["model"] == "m"
