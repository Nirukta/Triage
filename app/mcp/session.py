"""Per-incident MCP sessions: build both servers, connect in memory, load LangChain tools.

`incident_tools(...)` is an async context manager yielding `{"telemetry": [...], "changes": [...]}`.
The tool registry is checked against the fixed allowlists (SEC-03): a server exposing any other
tool name is a startup error, so a new tool cannot appear without a code review.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy.ext.asyncio import AsyncEngine

from app.mcp.changes import server as changes_server
from app.mcp.changes.clients.github import GitHub, GitHubSettings
from app.mcp.recording import NullEvidence, Recorder, recording_tool
from app.mcp.telemetry import server as telemetry_server
from app.mcp.telemetry.clients.grafana import Loki, Prometheus, TelemetrySourceSettings, Tempo
from app.mcp.telemetry.summarise.logs import TemplateStore
from app.mcp.toolkit import EvidenceStore, ToolRuntime
from app.quill_ops.interface import QuillOps

ALLOWLIST: dict[str, frozenset[str]] = {
    "telemetry": frozenset(telemetry_server.TOOLS),
    "changes": frozenset(changes_server.TOOLS),
}


class ToolRegistryError(RuntimeError):
    pass


@dataclass
class McpFactory:
    """Long-lived dependencies; `incident_tools()` builds the per-incident servers from them."""

    engine: AsyncEngine
    ops: QuillOps
    ops_read_token: str | None
    sources: TelemetrySourceSettings
    github: GitHub
    record: bool = False  # EVAL_RECORD=1: store every tool call for the evaluation harness

    @classmethod
    def from_env(cls, engine: AsyncEngine, ops: QuillOps, ops_read_token: str | None) -> McpFactory:
        return cls(engine, ops, ops_read_token, TelemetrySourceSettings(), GitHub(GitHubSettings()))

    def servers(
        self, incident_id: str, *, summarise: bool | None = None, evidence: EvidenceStore | None = None
    ) -> dict[str, FastMCP]:
        rt = ToolRuntime(
            evidence or EvidenceStore(self.engine),
            incident_id,
            summarise=self.sources.summarise_enabled if summarise is None else summarise,
        )
        tdeps = telemetry_server.TelemetryDeps(
            engine=self.engine,
            prometheus=Prometheus(self.sources),
            loki=Loki(self.sources),
            tempo=Tempo(self.sources),
            templates=TemplateStore(self.engine),
        )
        cdeps = changes_server.ChangesDeps(ops=self.ops, read_token=self.ops_read_token, github=self.github)
        return {
            "telemetry": telemetry_server.build_server(tdeps, rt),
            "changes": changes_server.build_server(cdeps, rt),
        }

    @asynccontextmanager
    async def incident_tools(
        self, incident_id: str, *, summarise: bool | None = None
    ) -> AsyncGenerator[dict[str, list[BaseTool]]]:
        async with AsyncExitStack() as stack:
            out: dict[str, list[BaseTool]] = {}
            for name, server in self.servers(incident_id, summarise=summarise).items():
                tools = await self._load(stack, name, server)
                check_registry(name, [t.name for t in tools])
                out[name] = tools
            if self.record:
                recorder = Recorder(self.engine)
                shadows = self.servers(incident_id, summarise=False, evidence=NullEvidence())
                for name, tools in out.items():
                    raw = {t.name: t for t in await self._load(stack, name, shadows[name])}
                    out[name] = [recording_tool(t, raw.get(t.name), recorder, incident_id) for t in tools]
            yield out

    @staticmethod
    async def _load(stack: AsyncExitStack, name: str, server: FastMCP) -> list[BaseTool]:
        session = await stack.enter_async_context(
            create_connected_server_and_client_session(server, read_timeout_seconds=timedelta(seconds=60))
        )
        return await load_mcp_tools(session, server_name=name)


def check_registry(server: str, names: list[str]) -> None:
    allowed = ALLOWLIST.get(server, frozenset())
    extra = set(names) - allowed
    if extra or len(names) != len(set(names)):
        raise ToolRegistryError(f"{server} exposes tools outside its allowlist: {sorted(extra)}")
