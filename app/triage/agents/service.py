# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""The real `Investigator` (used by the `triage.investigate` / `triage.resume` jobs).

Each run builds the incident's MCP sessions and the graph, then either starts the graph, continues
it from its last checkpoint (a worker restart mid-investigation), or resumes the approval interrupt
with the approval row. Every run is one span in the incident's trace.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.llm import LLMClient
from app.common.logging import get_logger
from app.common.telemetry import incident_trace_context
from app.mcp.session import McpFactory
from app.triage.agents.budget import Budgets, BudgetTracker
from app.triage.agents.graph import AgentDeps, GraphState, build_graph
from app.triage.agents.llm import AgentLLM
from app.triage.agents.ports import KnowledgePort, NotifierPort
from app.triage.agents.runner import ToolLike
from app.triage.contracts import ExecutorPort
from app.triage.events import StepEmitter
from app.triage.settings import TriageSettings

log = get_logger(__name__)
tracer = trace.get_tracer("app.triage.agents")
RECURSION_LIMIT = 150


@dataclass
class GraphInvestigator:
    engine: AsyncEngine
    llm: LLMClient
    emitter: StepEmitter
    settings: TriageSettings
    checkpointer: BaseCheckpointSaver[Any]
    mcp: McpFactory | None = None
    executor: ExecutorPort | None = None
    knowledge: KnowledgePort | None = None
    notifier: NotifierPort | None = None
    static_tools: dict[str, Sequence[ToolLike]] | None = None  # tests and replay
    # Evaluation: leave-one-scenario-out recall (past incidents of this family are hidden).
    recall_exclude_family: str | None = None

    @asynccontextmanager
    async def _graph(
        self, incident_id: str
    ) -> AsyncGenerator[tuple[CompiledStateGraph[Any, Any, Any, Any], RunnableConfig]]:
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT tokens_used, agent_mode FROM triage.incidents WHERE id = :i"),
                    {"i": incident_id},
                )
            ).first()
        tokens = int(row[0]) if row else 0
        mode = str(row[1]) if row and row[1] in ("multi", "single") else self.settings.agent_mode
        budgets = Budgets.from_settings(self.settings)
        tracker = BudgetTracker(incident_id, self.engine, budgets, tokens=tokens)
        async with self._tools(incident_id) as tools:
            deps = AgentDeps(
                engine=self.engine,
                llm=AgentLLM(self.llm, tracker, self.emitter, self.settings.agent_model_overrides),
                emitter=self.emitter,
                budgets=budgets,
                tracker=tracker,
                tools=tools,
                agent_mode=mode,  # type: ignore[arg-type]
                knowledge_enabled=self.settings.knowledge_enabled,
                validator_enabled=self.settings.validator_enabled,
                executor=self.executor,
                knowledge=self.knowledge,
                notifier=self.notifier,
                recall_exclude_family=self.recall_exclude_family,
            )
            graph = build_graph(deps).compile(checkpointer=self.checkpointer)
            config: RunnableConfig = {
                "configurable": {"thread_id": incident_id},
                "recursion_limit": RECURSION_LIMIT,
            }
            yield graph, config

    @asynccontextmanager
    async def _tools(self, incident_id: str) -> AsyncGenerator[dict[str, Sequence[ToolLike]]]:
        if self.static_tools is not None:
            yield self.static_tools
            return
        if self.mcp is None:
            yield {}
            return
        async with self.mcp.incident_tools(incident_id) as tools:
            yield dict(tools)

    async def investigate(self, incident_id: str) -> None:
        with tracer.start_as_current_span(
            "agent.investigate", context=incident_trace_context(incident_id)
        ) as span:
            span.set_attribute("incident_id", incident_id)
            async with self._graph(incident_id) as (graph, config):
                snapshot = await graph.aget_state(config)
                if snapshot.next:
                    log.info("investigation_continued", next=list(snapshot.next))
                    await graph.ainvoke(None, config)
                    return
                if snapshot.values:
                    log.info("investigation_already_done")
                    return
                now = datetime.now(UTC)
                start = GraphState(incident_id=incident_id, window=(now - timedelta(minutes=30), now))
                await graph.ainvoke(start, config)

    async def resume(self, incident_id: str, payload: dict[str, Any]) -> None:
        value = await self._resume_value(payload)
        with tracer.start_as_current_span(
            "agent.resume", context=incident_trace_context(incident_id)
        ) as span:
            span.set_attribute("incident_id", incident_id)
            async with self._graph(incident_id) as (graph, config):
                snapshot = await graph.aget_state(config)
                if "await_approval" not in (snapshot.next or ()):
                    log.warning("resume_without_pending_approval", next=list(snapshot.next or ()))
                    return
                await graph.ainvoke(Command(resume=value), config)

    async def _resume_value(self, payload: dict[str, Any]) -> dict[str, Any]:
        approval_id = payload.get("approval_id")
        if not approval_id:
            return {"decision": str(payload.get("decision", "expired"))}
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT a.id, a.decision, a.reason, a.channel, u.github_login, a.proposal_hash FROM triage.approvals a "
                        "JOIN triage.users u ON u.id = a.user_id WHERE a.id = :id"
                    ),
                    {"id": approval_id},
                )
            ).first()
        if row is None:
            return {"decision": "expired"}
        return {
            "approval_id": row[0],
            "decision": row[1],
            "reason": row[2],
            "channel": row[3],
            "by": row[4],
            "proposal_hash": row[5],
        }
