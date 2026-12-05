# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""Replay tools: the agents get the real tool names and schemas, but each call is answered from a
cassette. Evidence IDs are re-minted: every replayed result that carried an evidence ID is stored
again for the replay incident, so citations resolve in the UI and the validator."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

from app.mcp.changes import server as changes_server
from app.mcp.telemetry import server as telemetry_server
from app.mcp.toolkit import EvidenceStore, ToolRuntime
from eval.recorder.cassette import Cassette

ToolSchema = tuple[str, str, dict[str, Any]]


async def tool_schemas() -> dict[str, list[ToolSchema]]:
    """Names, descriptions and input schemas of both MCP servers (nothing is called)."""
    rt = ToolRuntime(EvidenceStore(None), "schema")  # type: ignore[arg-type]
    servers = {
        "telemetry": telemetry_server.build_server(None, rt),  # type: ignore[arg-type]
        "changes": changes_server.build_server(None, rt),  # type: ignore[arg-type]
    }
    out: dict[str, list[ToolSchema]] = {}
    for name, server in servers.items():
        out[name] = [(t.name, t.description or "", dict(t.inputSchema)) for t in await server.list_tools()]
    return out


class ReplayContext:
    def __init__(
        self,
        cassette: Cassette,
        injected_at: datetime,
        incident_id: str,
        evidence: EvidenceStore | None,
        *,
        raw: bool = False,
    ) -> None:
        self.cassette = cassette
        self.injected_at = injected_at
        self.incident_id = incident_id
        self.evidence = evidence
        self.raw = raw
        self.calls = 0

    async def answer(self, tool: str, args: dict[str, Any]) -> str:
        self.calls += 1
        text, hit = self.cassette.lookup(tool, args, self.injected_at, raw=self.raw)
        if not hit or self.evidence is None:
            return text
        return await self._remint(tool, args, text)

    async def _remint(self, tool: str, args: dict[str, Any], text: str) -> str:
        try:
            result = json.loads(text)
        except ValueError:
            return text
        if self.evidence is None or not isinstance(result, dict) or not result.get("evidence_id"):
            return text
        summary = result.get("summary")
        result["evidence_id"] = await self.evidence.store(
            incident_id=self.incident_id,
            source=str(result.get("source") or "metrics"),
            tool=tool,
            query=json.dumps(args, default=str)[:2000],
            finding=json.dumps(summary, default=str)[:300],
            summary=summary,
            full_result=summary,
            link=result.get("link"),
            window=None,
        )
        return json.dumps(result, default=str)


def replay_tools(schemas: dict[str, list[ToolSchema]], ctx: ReplayContext) -> dict[str, Sequence[BaseTool]]:
    def make(name: str, description: str, schema: dict[str, Any]) -> BaseTool:
        async def call(**kwargs: Any) -> str:
            return await ctx.answer(name, kwargs)

        return StructuredTool.from_function(
            coroutine=call, name=name, description=description, args_schema=schema
        )

    return {server: [make(*s) for s in specs] for server, specs in schemas.items()}
