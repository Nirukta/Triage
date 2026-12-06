"""Tool-call recording for the evaluation harness (`EVAL_RECORD=1`, spec section 14).

Every tool the agents call is wrapped: the call goes through unchanged, and the tool name, the
arguments, the text the agent saw and (for ablation A4) the unsummarised result of the same call
are stored in `triage.tool_recordings`. The unsummarised call uses a throwaway evidence store, so
it adds no evidence rows. Recording failures are logged and never fail the investigation.
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.ids import new_id
from app.common.logging import get_logger
from app.mcp.toolkit import EvidenceStore

log = get_logger(__name__)


def text_of(raw: Any) -> str:
    """MCP tool output (str, content blocks or (content, artifact)) as text."""
    if isinstance(raw, tuple):
        raw = raw[0]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        return "".join(
            str(b.get("text", "")) if isinstance(b, dict) else str(b)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            for b in raw  # pyright: ignore[reportUnknownVariableType]
        )
    return str(raw)  # pyright: ignore[reportUnknownArgumentType]


class NullEvidence(EvidenceStore):
    """Evidence store for the unsummarised shadow call: returns an ID, writes nothing."""

    def __init__(self) -> None:
        super().__init__(None)  # type: ignore[arg-type]

    async def store(self, **_: Any) -> str:
        return f"ev_shadow_{new_id().replace('-', '')[:12]}"


class Recorder:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def save(
        self, incident_id: str, tool: str, args: dict[str, Any], result: str, raw_result: str | None
    ) -> None:
        try:
            async with self._engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO triage.tool_recordings (incident_id, tool, args, result, raw_result) "
                        "VALUES (:i, :t, CAST(:a AS JSONB), :r, :raw)"
                    ),
                    {
                        "i": incident_id,
                        "t": tool,
                        "a": json.dumps(args, default=str),
                        "r": result,
                        "raw": raw_result,
                    },
                )
        except Exception as exc:
            log.warning("tool_recording_failed", tool=tool, error_type=type(exc).__name__)


def recording_tool(tool: BaseTool, shadow: BaseTool | None, recorder: Recorder, incident_id: str) -> BaseTool:
    async def call(**kwargs: Any) -> str:
        result = text_of(await tool.ainvoke(kwargs))
        raw: str | None = None
        if shadow is not None:
            try:
                raw = text_of(await shadow.ainvoke(kwargs))
            except Exception as exc:
                log.warning("tool_shadow_failed", tool=tool.name, error_type=type(exc).__name__)
        await recorder.save(incident_id, tool.name, kwargs, result, raw)
        return result

    return StructuredTool.from_function(
        coroutine=call, name=tool.name, description=tool.description, args_schema=tool.args_schema
    )
