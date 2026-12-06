# pyright: reportArgumentType=false
"""Summariser unit tests on recorded-style payloads (metrics, Drain3 logs, traces, migrations)."""

from __future__ import annotations

from datetime import timedelta

from app.mcp.changes import migrations as mig
from app.mcp.telemetry.summarise import logs as log_sum
from app.mcp.telemetry.summarise import metrics as metric_sum
from app.mcp.telemetry.summarise import traces as trace_sum
from tests.mcp.fakes import T0, matrix


def test_metric_summary_finds_change_point_and_ratio() -> None:
    base = matrix({"route": "/x"}, T0 - timedelta(minutes=30), [1.0] * 30)
    inc = matrix({"route": "/x"}, T0, [1.0] * 10 + [5.0] * 20)
    [s] = metric_sum.summarise_matrix([inc], [base])
    assert s["baseline"]["median"] == 1.0
    assert s["incident"]["median"] == 5.0
    assert s["change_ratio"] == 5.0
    assert s["change_point"] == (T0 + timedelta(minutes=10)).isoformat()
    assert len(s["sparkline"]) == 30


def test_flat_series_has_no_change_point_and_nan_dropped() -> None:
    inc = matrix({}, T0, [2.0] * 40)
    inc["values"].append([T0.timestamp() + 9999, "NaN"])
    s = metric_sum.summarise_series(inc, None)
    assert s["change_point"] is None
    assert len(s["sparkline"]) == 30
    assert metric_sum.change_magnitude({"change_ratio": 1.0}) == 0


def _line(ts_min: int, event: str, level: str = "info", **kw: object) -> tuple[int, str, dict[str, str]]:
    import json

    body = {"ts": "x", "level": level, "event": event, "trace_id": "abc", **kw}
    return (int((T0 + timedelta(minutes=ts_min)).timestamp() * 1e9), json.dumps(body), {})


def test_log_templates_mark_new_errors() -> None:
    state = log_sum._State(log_sum.TemplateMiner(None, log_sum._config()))  # pyright: ignore[reportPrivateUsage]
    baseline = [_line(-20 + i % 10, "request_done", route="/api/x", status=200) for i in range(30)]
    log_sum.learn(state, baseline)
    incident = (
        [_line(i % 20, "request_done", route="/api/x", status=200) for i in range(40)]
        + [_line(5 + i % 5, "llm_rate_limited", "warning", model="llama", attempt=i) for i in range(12)]
        + [_line(6, "db_pool_timeout", "error", waited_s=10)]
    )
    summary = log_sum.summarise_logs(state, incident, T0)
    assert summary["total_lines"] == 53
    assert summary["level_counts"] == {"error": 1, "warning": 12, "info": 40}
    by = {t["template"].split()[0]: t for t in summary["templates"]}
    assert by["llm_rate_limited"]["is_new_since_start"]
    assert by["llm_rate_limited"]["count"] == 12
    assert not by["request_done"]["is_new_since_start"]
    assert summary["templates"][0]["template"].startswith(("db_pool_timeout", "llm_rate_limited"))
    assert all(len(t["examples"]) <= 3 for t in summary["templates"])


def test_parse_plain_lines() -> None:
    assert log_sum.parse_line("2026 ERROR boom") == ("error", "2026 ERROR boom")
    assert log_sum.parse_line("WARN slow")[0] == "warning"


def _span(
    sid: str, parent: str | None, name: str, start: int, end: int, error: bool = False
) -> dict[str, object]:
    s: dict[str, object] = {
        "spanId": sid,
        "name": name,
        "startTimeUnixNano": str(start * 1_000_000),
        "endTimeUnixNano": str(end * 1_000_000),
        "attributes": [{"key": "db.system", "value": {"stringValue": "postgresql"}}],
    }
    if parent:
        s["parentSpanId"] = parent
    if error:
        s["status"] = {"code": "STATUS_CODE_ERROR"}
    return s


TRACE = {
    "batches": [
        {
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "quill-api"}}]},
            "scopeSpans": [
                {
                    "spans": [
                        _span("a", None, "chat", 0, 3000),
                        _span("b", "a", "rag.retrieve", 10, 2600),
                        _span("c", "b", "rag.vector_search", 20, 2500, error=True),
                        _span("d", "a", "llm.generate", 2600, 2990),
                    ]
                }
            ],
        }
    ]
}


def test_trace_critical_path_and_self_time() -> None:
    s = trace_sum.summarise_trace(TRACE)
    assert [p["name"] for p in s["critical_path"]] == ["chat", "llm.generate"]
    assert s["critical_path"][0]["self_ms"] == 20.0  # 3000 - covered 10..2990
    assert s["errors"][0]["name"] == "rag.vector_search"
    brief = trace_sum.trace_brief("t1", TRACE)
    assert brief["error"] and brief["slowest_spans"][0]["name"] == "chat"


def test_search_brief_from_span_sets() -> None:
    hit = {
        "traceID": "t2",
        "rootServiceName": "quill-api",
        "rootTraceName": "chat",
        "durationMs": 4100,
        "spanSet": {
            "spans": [
                {
                    "name": "rag.vector_search",
                    "durationNanos": "3900000000",
                    "attributes": [{"key": "status", "value": {"stringValue": "error"}}],
                }
            ]
        },
    }
    b = trace_sum.search_brief(hit)
    assert b["error"] and b["slowest_spans"][0]["duration_ms"] == 3900.0


MIGRATION = '''
"""drop chunks index"""
revision: str = "0007"
down_revision: str | None = "0006"

def upgrade() -> None:
    op.drop_index("chunks_document_id", table_name="chunks", schema="quill")

def downgrade() -> None:
    op.create_index("chunks_document_id", "chunks", ["document_id"], schema="quill")
'''
SQL_MIGRATION = """
revision = "0006"
down_revision = "0005"
SQL = "CREATE INDEX IF NOT EXISTS docs_owner ON quill.documents (owner_id)"

def upgrade() -> None:
    run(SQL)

def downgrade() -> None:
    run("DROP INDEX docs_owner")
"""


def test_migration_operations_and_chain() -> None:
    assert mig.operations(MIGRATION) == ["drop_index chunks_document_id"]
    assert mig.operations(SQL_MIGRATION) == ["create_index docs_owner"]
    files = {"7.py": MIGRATION, "6.py": SQL_MIGRATION}
    assert mig.chain(files, "0007", "0005") == ["0006", "0007"]
    assert mig.chain(files, "0007", "0006") == ["0007"]
