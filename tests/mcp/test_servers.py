# pyright: reportArgumentType=false
"""Both FastMCP servers through the in-memory client: one call per tool, registry allowlist (SEC-03)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from mcp import ClientSession
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from app.mcp.changes import server as changes_server
from app.mcp.changes.clients.github import GitHub, GitHubSettings
from app.mcp.session import ALLOWLIST, ToolRegistryError, check_registry
from app.mcp.telemetry import server as telemetry_server
from app.mcp.telemetry.clients.grafana import Loki, Prometheus, Tempo
from app.mcp.telemetry.summarise import logs as log_sum
from app.mcp.toolkit import ToolRuntime
from app.quill_ops.interface import QuillOps
from tests.mcp.fakes import evidence, json_transport, matrix, prom_response, sources

NOW = datetime.now(UTC).replace(second=0, microsecond=0)
START = NOW - timedelta(minutes=30)


class MemoryTemplates(log_sum.TemplateStore):
    def __init__(self) -> None:
        self.saved: dict[str, log_sum._State] = {}  # pyright: ignore[reportPrivateUsage]

    async def load(self, service: str) -> log_sum._State:  # pyright: ignore[reportPrivateUsage]
        return self.saved.get(service) or log_sum._State(log_sum.TemplateMiner(None, log_sum._config()))  # pyright: ignore[reportPrivateUsage]

    async def save(self, service: str, state: log_sum._State) -> None:  # pyright: ignore[reportPrivateUsage]
        self.saved[service] = state


def telemetry_api(request: httpx.Request) -> Any:
    path = request.url.path
    q = dict(request.url.params)
    if path.startswith("/api/prom") and path.endswith("/api/v1/query_range"):
        start = datetime.fromtimestamp(float(q["start"]), UTC)
        incident = float(q["start"]) >= START.timestamp() - 1
        vals = [1.0] * 10 + [8.0] * 20 if incident else [1.0] * 30
        return prom_response([matrix({"outcome": "rate_limited"}, start, vals)])
    if path.endswith("/api/v1/query"):
        incident = float(q["time"]) >= NOW.timestamp() - 1
        return {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [
                    {
                        "metric": {"model": "llama", "outcome": "rate_limited"},
                        "value": [0, "40" if incident else "1"],
                    }
                ],
            },
        }
    if path.endswith("/loki/api/v1/query_range"):
        t = int(float(q["end"]))
        lines = [
            [
                str(t - i * 1_000_000_000),
                json.dumps({"level": "warning", "event": "llm_rate_limited", "model": "llama"}),
            ]
            for i in range(5)
        ]
        return {"data": {"result": [{"stream": {"service_name": "quill-api"}, "values": lines}]}}
    if path.endswith("/api/search"):
        return {
            "traces": [
                {
                    "traceID": "abc123",
                    "rootServiceName": "quill-api",
                    "rootTraceName": "chat",
                    "durationMs": 4000,
                }
            ]
        }
    if "/api/traces/" in path:
        return {
            "batches": [
                {
                    "resource": {
                        "attributes": [{"key": "service.name", "value": {"stringValue": "quill-api"}}]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "spanId": "a",
                                    "name": "chat",
                                    "startTimeUnixNano": "0",
                                    "endTimeUnixNano": "4000000000",
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    return httpx.Response(404)


class FakeStore:
    async def deploys(self, since: datetime | None) -> list[dict[str, Any]]:
        rows = [
            {
                "sha": "a" * 40,
                "at": (NOW - timedelta(hours=3)).isoformat(),
                "actor": "render",
                "alembic_head": "0006",
                "previous_sha": None,
                "workflow_run_url": None,
            },
            {
                "sha": "b" * 40,
                "at": (NOW - timedelta(minutes=20)).isoformat(),
                "actor": "render",
                "alembic_head": "0007",
                "previous_sha": "a" * 40,
                "workflow_run_url": None,
            },
        ]
        return [r for r in rows if since is None or datetime.fromisoformat(r["at"]) >= since]

    async def events(self, since: datetime | None, kind: str | None) -> list[dict[str, Any]]:
        at = (NOW - timedelta(minutes=15)).isoformat()
        data = {
            "config": [
                {
                    "subject": "prompt.chat",
                    "old_value": {"version": 1, "value": "a"},
                    "new_value": {"version": 2, "value": "b"},
                    "actor": "x",
                    "at": at,
                },
                {
                    "subject": "env:LLM_MODEL_STRONG",
                    "old_value": {"value": None},
                    "new_value": {"value": "new-model"},
                    "actor": "render",
                    "at": at,
                },
            ],
            "flag": [
                {
                    "subject": "answer_cache",
                    "old_value": {"enabled": True},
                    "new_value": {"enabled": False},
                    "actor": "x",
                    "at": at,
                }
            ],
            "service": [
                {
                    "subject": "start",
                    "old_value": None,
                    "new_value": {
                        "action": "start",
                        "deploy_sha": "b" * 40,
                        "reason": "settings were changed on the host (LLM_MODEL_STRONG)",
                    },
                    "actor": "render",
                    "at": at,
                }
            ],
        }
        return data.get(kind or "", [])

    async def config_history(self, since: datetime | None) -> list[dict[str, Any]]:
        return [
            {"key": "prompt.chat", "version": 1, "value": "Answer briefly."},
            {
                "key": "prompt.chat",
                "version": 2,
                "value": "Answer briefly.\nAlways quote every source in full.",
            },
        ]


MIG = 'revision = "0007"\ndown_revision = "0006"\ndef upgrade():\n    op.drop_index("chunks_document_id")\ndef downgrade():\n    pass\n'


def github_api(request: httpx.Request) -> Any:
    import base64

    path = request.url.path
    if "/compare/" in path:
        return {
            "commits": [{"sha": "b" * 40, "commit": {"message": "Drop index"}}],
            "files": [
                {
                    "filename": "app/migrations/versions/0007_drop.py",
                    "status": "added",
                    "additions": 9,
                    "deletions": 0,
                }
            ],
        }
    if "/commits/" in path:
        return {
            "sha": "b" * 40,
            "commit": {"message": "Drop unused index\n\nbody", "author": {"name": "dev"}},
            "files": [
                {
                    "filename": "app/migrations/versions/0007_drop.py",
                    "additions": 9,
                    "deletions": 0,
                    "patch": "@@ -0,0 +1 @@\n+op.drop_index",
                }
            ],
        }
    if path.endswith("/contents/app/migrations/versions"):
        return [{"name": "0007_drop.py"}]
    if path.endswith("0007_drop.py"):
        return {"encoding": "base64", "content": base64.b64encode(MIG.encode()).decode()}
    return httpx.Response(404)


@asynccontextmanager
async def connect(server: FastMCP) -> AsyncIterator[ClientSession]:
    async with create_connected_server_and_client_session(server) as s:
        yield s


async def call(session: ClientSession, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    res = await session.call_tool(tool, args)
    text = res.content[0].text  # type: ignore[union-attr]
    return cast(dict[str, Any], json.loads(text))


def telemetry(rt: ToolRuntime, api: Callable[[httpx.Request], Any] = telemetry_api) -> FastMCP:
    src = sources()
    t = json_transport(api)
    deps = telemetry_server.TelemetryDeps(
        engine=cast(AsyncEngine, None),
        prometheus=Prometheus(src, t),
        loki=Loki(src, t),
        tempo=Tempo(src, t),
        templates=MemoryTemplates(),
    )
    return telemetry_server.build_server(deps, rt)


def changes(rt: ToolRuntime) -> FastMCP:
    gh = GitHub(
        GitHubSettings(github_repo="o/r", github_read_token=SecretStr("t")), json_transport(github_api)
    )
    ops = cast(QuillOps, type("Ops", (), {}))
    store = FakeStore()

    class Ops:
        async def deploys(self, token: str | None, since: datetime | None) -> list[dict[str, Any]]:
            return await store.deploys(since)

        async def events(
            self, token: str | None, since: datetime | None, kind: str | None
        ) -> list[dict[str, Any]]:
            return await store.events(since, kind)

        async def config_history(self, token: str | None, since: datetime | None) -> list[dict[str, Any]]:
            return await store.config_history(since)

    ops = cast(QuillOps, Ops())
    return changes_server.build_server(changes_server.ChangesDeps(ops=ops, read_token="r", github=gh), rt)


W = {"start": START.isoformat(), "end": NOW.isoformat()}


async def test_telemetry_tools() -> None:
    store, mem = evidence()
    rt = ToolRuntime(store, "inc1")
    async with connect(telemetry(rt)) as s:
        names = [t.name for t in (await s.list_tools()).tools]
        assert set(names) == ALLOWLIST["telemetry"]
        r = await call(s, "query_metrics", {"promql": "x", **W})
        assert r["error"] is None and r["summary"]["series"][0]["change_ratio"] == 8.0
        r = await call(s, "top_changed_metrics", {"service": "quill-api", **W, "limit": 3})
        assert r["error"] is None and len(r["summary"]["series"]) == 3
        r = await call(s, "query_logs", {"service": "quill-api", "logql": None, **W})
        assert r["summary"]["templates"][0]["template"].startswith("llm_rate_limited")
        r = await call(s, "query_traces", {"traceql": "{}", **W})
        assert r["summary"]["matched"] == 1
        r = await call(s, "get_trace", {"trace_id": "abc123"})
        assert r["summary"]["critical_path"][0]["name"] == "chat"
        r = await call(s, "get_trace", {"trace_id": "not-hex!"})
        assert r["error"]["code"] == "bad_query"
        r = await call(s, "get_llm_stats", {**W, "group_by": "model"})
        assert r["summary"]["groups"][0]["key"] == "llama"
        r = await call(s, "get_quality_signals", W)
        assert r["error"] is None
        r = await call(s, "get_anomaly_context", {"incident_id": "someone-else"})
        assert r["error"]["code"] == "not_found"
    assert len(mem.rows) == 7
    for row in mem.rows:
        assert len(json.dumps(row["summary"]).split()) < 1500


async def test_error_log_search_falls_back_to_warnings() -> None:
    queries: list[str] = []

    def api(request: httpx.Request) -> Any:
        query = dict(request.url.params).get("query", "")
        if request.url.path.endswith("/loki/api/v1/query_range"):
            queries.append(query)
            if "warn" not in query:
                return {"data": {"result": []}}
        return telemetry_api(request)

    store, _ = evidence()
    async with connect(telemetry(ToolRuntime(store, "inc1"), api)) as s:
        r = await call(s, "query_logs", {"service": "quill-api", "logql": None, "level": "error", **W})
    assert r["summary"]["level_counts"] == {"error": 0, "warning": 5, "info": 0}
    assert "warn" not in queries[0] and "warn" in queries[1]
    assert "these are the warnings" in json.dumps(r)


async def test_changes_tools() -> None:
    store, mem = evidence()
    rt = ToolRuntime(store, "inc1")
    since = (NOW - timedelta(hours=1)).isoformat()
    async with connect(changes(rt)) as s:
        names = [t.name for t in (await s.list_tools()).tools]
        assert set(names) == ALLOWLIST["changes"]
        r = await call(s, "list_deploys", {"since": since})
        assert (
            r["summary"]["deploys"][0]["is_current"]
            and r["summary"]["deploys"][0]["message_first_line"] == "Drop unused index"
        )
        r = await call(s, "get_commit_diff", {"sha": "b" * 40})
        assert "+op.drop_index" in r["summary"]["diff"]
        r = await call(s, "compare_deploys", {"base_sha": "a" * 7, "head_sha": "b" * 7})
        assert r["summary"]["migrations_added"] == ["app/migrations/versions/0007_drop.py"]
        r = await call(s, "list_config_changes", {"since": since})
        assert r["summary"]["changes"][0]["new_version"] == 2
        host = r["summary"]["changes"][1]
        assert (host["old_value_preview"], host["new_value_preview"]) == ("(not set)", "new-model")
        assert any("no action can revert" in n for n in r["notes"])
        r = await call(s, "get_prompt_diff", {"key": "prompt.chat", "version_a": 1, "version_b": 2})
        assert r["summary"]["token_delta"] > 0 and "+Always quote" in r["summary"]["diff"]
        r = await call(s, "get_prompt_diff", {"key": "prompt.chat", "version_a": 1, "version_b": 9})
        assert r["error"]["code"] == "not_found"
        r = await call(s, "list_migrations", {"since": since})
        assert r["summary"]["migrations"] == [
            {
                "revision": "0007",
                "applied_at": r["summary"]["migrations"][0]["applied_at"],
                "deploy_sha": "b" * 40,
                "operations": ["drop_index chunks_document_id"],
            }
        ]
        r = await call(s, "list_flag_changes", {"since": since})
        assert r["summary"]["changes"][0] == {
            "name": "answer_cache",
            "old": True,
            "new": False,
            "actor": "x",
            "at": r["summary"]["changes"][0]["at"],
        }
        r = await call(s, "get_service_events", {"since": since})
        assert r["summary"]["events"][0]["action"] == "start"
        assert "settings were changed" in mem.rows[-1]["finding"]


def test_registry_rejects_unknown_tools() -> None:
    check_registry("telemetry", list(telemetry_server.TOOLS))
    with pytest.raises(ToolRegistryError):
        check_registry("telemetry", [*telemetry_server.TOOLS, "run_shell"])
    with pytest.raises(ToolRegistryError):
        check_registry("changes", ["query_metrics"])


def test_every_tool_description_has_use_dont_and_example() -> None:
    for build in (telemetry, changes):
        store, _ = evidence()
        server = build(ToolRuntime(store, "i"))
        for tool in server._tool_manager.list_tools():  # pyright: ignore[reportPrivateUsage]
            d = " ".join((tool.description or "").split())
            assert "Use " in d and "Do not use" in d and "Example:" in d, tool.name
