# pyright: reportArgumentType=false
"""The whole investigation graph on a real database, with a scripted LLM and fake tools.

1. diagnose → propose → interrupt for approval → resume (approve) → execute → verify → postmortem;
2. checkpoint resume: the worker "dies" in `assess`; a fresh investigator continues from the last
   Postgres checkpoint and finishes (spec section 9, "Checkpointing").
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.ids import new_id
from app.triage.agents.budget import Budgets, BudgetTracker
from app.triage.agents.checkpoint import open_checkpointer, serializer
from app.triage.agents.graph import AgentDeps, GraphState, build_graph
from app.triage.agents.llm import AgentLLM
from app.triage.agents.service import GraphInvestigator
from app.triage.api import service
from app.triage.events import Broadcaster, StepEmitter
from app.triage.settings import TriageSettings
from tests.triage.fakes import FakeExecutor, RoleScriptedLLM, fake_tool

pytestmark = pytest.mark.integration


def h(
    id_: str, status: str, conf: float, ev: list[str], cat: str = "deploy", ref: str | None = None
) -> dict[str, Any]:
    return {
        "id": id_,
        "statement": f"hypothesis {id_}",
        "category": cat,
        "component": "quill-api",
        "change_ref": ref,
        "status": status,
        "confidence": conf,
        "evidence_ids": ev,
    }


def script() -> dict[str, list[Any]]:
    return {
        "orchestrator_plan": [
            {
                "thought": "two candidates",
                "hypotheses": [
                    h("h1", "open", 0.4, [], ref="sha:bbb"),
                    h("h2", "open", 0.3, [], "dependency"),
                ],
                "tasks": [
                    {"agent": "telemetry", "goal": "errors?", "hypotheses_to_test": ["h1", "h2"]},
                    {"agent": "changes", "goal": "deploys?", "hypotheses_to_test": ["h1"]},
                ],
            }
        ],
        "telemetry": [
            [("query_metrics", {"i": 1})],
            {
                "agent": "telemetry",
                "findings": [
                    {
                        "id": "ev_query_metrics_1",
                        "source": "metrics",
                        "tool": "query_metrics",
                        "query": "q",
                        "finding": "5xx up at 10:02",
                    }
                ],
                "verdicts": [
                    {
                        "hypothesis_id": "h2",
                        "verdict": "refutes",
                        "reason": "llm fine",
                        "evidence_ids": ["ev_query_metrics_1"],
                    }
                ],
            },
        ],
        "changes": [
            [("list_deploys", {"i": 1})],
            {
                "agent": "changes",
                "findings": [
                    {
                        "id": "ev_list_deploys_1",
                        "source": "git",
                        "tool": "list_deploys",
                        "query": "q",
                        "finding": "bbb deployed 10:00",
                    }
                ],
                "verdicts": [
                    {
                        "hypothesis_id": "h1",
                        "verdict": "supports",
                        "reason": "deploy before onset",
                        "evidence_ids": ["ev_list_deploys_1"],
                    }
                ],
            },
        ],
        "orchestrator_assess": [
            {
                "thought": "deploy it is",
                "hypotheses": [
                    h("h1", "supported", 0.85, ["ev_query_metrics_1", "ev_list_deploys_1"], ref="sha:bbb"),
                    h("h2", "refuted", 0.05, ["ev_query_metrics_1"], "dependency"),
                ],
            }
        ],
        "validator": [
            {
                "items": [
                    {"evidence_id": "ev_query_metrics_1", "supports": True},
                    {"evidence_id": "ev_list_deploys_1", "supports": True},
                ]
            }
        ],
        "orchestrator_conclude": [
            {
                "outcome": "diagnosed",
                "ranked": [h("h1", "supported", 0.85, [])],
                "summary": "Deploy bbb broke chat.",
                "proposal": {
                    "action": "rollback_deploy",
                    "params": {"sha": "aaa"},
                    "expected_effect": "errors stop",
                    "risk": "medium",
                    "undo": {"action": "rollback_deploy", "params": {"sha": "bbb"}},
                },
            }
        ],
        "verify": [{"verdict": "recovered", "reason": "5xx back to 0", "evidence_ids": []}],
        "postmortem": [
            {
                "title": "Chat 5xx after deploy",
                "markdown": "# Chat 5xx after deploy\n\n## Summary\nRolled back.",
            }
        ],
    }


async def make_incident(engine: AsyncEngine) -> str:
    async with engine.begin() as conn:
        inc = await service.create_incident(
            conn,
            title="[test] graph",
            severity="critical",
            service="quill-api",
            triage_version="test",
            agent_mode="multi",
            prompt_versions={},
        )
        await conn.execute(
            text(
                "INSERT INTO triage.alerts (id, source, fingerprint, name, labels, starts_at, payload, incident_id) "
                "VALUES (:id, 'manual', :fp, 'QuillHighErrorRate', CAST(:l AS JSONB), :s, CAST(:p AS JSONB), :i)"
            ),
            {
                "id": new_id(),
                "fp": f"test:{new_id()}",
                "l": json.dumps({"severity": "critical"}),
                "s": datetime.now(UTC) - timedelta(minutes=5),
                "p": "{}",
                "i": inc["id"],
            },
        )
    return str(inc["id"])


async def cleanup(engine: AsyncEngine, incident_id: str, psycopg_url: str | None = None) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "DELETE FROM triage.approvals WHERE proposal_id IN (SELECT id FROM triage.proposals WHERE incident_id = :i)"
            ),
            {"i": incident_id},
        )
        for table in ("agent_steps", "evidence", "hypotheses", "proposals", "alerts", "postmortems"):
            await conn.execute(text(f"DELETE FROM triage.{table} WHERE incident_id = :i"), {"i": incident_id})
        await conn.execute(text("DELETE FROM triage.incidents WHERE id = :i"), {"i": incident_id})
        await conn.execute(
            text("DELETE FROM public.jobs WHERE payload->>'incident_id' = :i"), {"i": incident_id}
        )
    if psycopg_url:
        import psycopg

        async with await psycopg.AsyncConnection.connect(
            psycopg_url, autocommit=True, prepare_threshold=None
        ) as c:
            for t in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                await c.execute(f"DELETE FROM {t} WHERE thread_id = %s", (incident_id,))


def deps_for(
    engine: AsyncEngine, llm: RoleScriptedLLM, incident_id: str, executor: FakeExecutor
) -> AgentDeps:
    emitter = StepEmitter(engine, Broadcaster())
    tracker = BudgetTracker(incident_id, engine, Budgets())
    tools = {
        "telemetry": [fake_tool("query_metrics", "metrics")[0]],
        "changes": [fake_tool("list_deploys", "git")[0]],
    }

    async def no_sleep(_: float) -> None:
        return None

    return AgentDeps(
        engine=engine,
        llm=AgentLLM(llm, tracker, emitter),
        emitter=emitter,
        budgets=Budgets(),
        tracker=tracker,  # type: ignore[arg-type]
        tools=tools,
        executor=executor,
        knowledge_enabled=False,
        verify_poll_s=0,
        sleep=no_sleep,
    )


async def test_full_flow_with_approval(engine: AsyncEngine) -> None:
    incident_id = await make_incident(engine)
    try:
        llm = RoleScriptedLLM(script())
        executor = FakeExecutor()
        graph = build_graph(deps_for(engine, llm, incident_id, executor)).compile(
            checkpointer=InMemorySaver(serde=serializer())
        )
        config: Any = {"configurable": {"thread_id": incident_id}, "recursion_limit": 100}
        now = datetime.now(UTC)
        out = await graph.ainvoke(
            GraphState(incident_id=incident_id, window=(now - timedelta(minutes=30), now)), config
        )
        assert "__interrupt__" in out
        async with engine.connect() as conn:
            inc = await service.get_incident(conn, incident_id)
            prop = (
                await conn.execute(
                    text("SELECT id, status, action FROM triage.proposals WHERE incident_id = :i"),
                    {"i": incident_id},
                )
            ).one()
        assert inc["status"] == "awaiting_approval"
        assert prop[1] == "awaiting_approval" and prop[2] == "rollback_deploy"
        assert executor.checks == [(incident_id, "rollback_deploy", {"sha": "aaa"})]

        await graph.ainvoke(Command(resume={"decision": "approve", "approval_id": "appr1"}), config)
        assert executor.runs and executor.runs[0][0] == prop[0] and executor.runs[0][2] == "appr1"
        async with engine.connect() as conn:
            inc = await service.get_incident(conn, incident_id)
            pm = await service.get_postmortem(conn, incident_id)
            steps = [
                r[0]
                for r in (
                    await conn.execute(
                        text("SELECT step_type FROM triage.agent_steps WHERE incident_id = :i ORDER BY seq"),
                        {"i": incident_id},
                    )
                )
            ]
        assert inc["status"] == "resolved"
        assert inc["tokens_used"] > 0
        assert inc["decision"]["outcome"] == "diagnosed" and inc["decision"]["ranked"][0]["id"] == "h1"
        assert "Rolled back" in pm["markdown"]
        for kind in (
            "node_start",
            "tool_call",
            "tool_result",
            "hypothesis",
            "proposal",
            "action",
            "verification",
            "status",
        ):
            assert kind in steps, kind
        assert all(not v for v in llm.replies.values()), {k: len(v) for k, v in llm.replies.items() if v}
    finally:
        await cleanup(engine, incident_id)


async def test_checkpoint_resume_after_worker_crash(engine: AsyncEngine, psycopg_url: str) -> None:
    incident_id = await make_incident(engine)
    saver, pool = await open_checkpointer(psycopg_url)
    try:
        replies = script()
        executor = FakeExecutor(allowed=False)  # policy rejects twice -> no action, straight to postmortem
        replies["orchestrator_conclude"].append(
            {
                "outcome": "diagnosed",
                "ranked": [],
                "summary": "Deploy bbb broke chat.",
                "proposal": None,
                "no_action_reason": "policy rejected the rollback",
            }
        )
        crashing = RoleScriptedLLM(replies, fail_on="orchestrator_assess")
        settings = TriageSettings(knowledge_enabled=False)
        emitter = StepEmitter(engine, Broadcaster())
        tools = {
            "telemetry": [fake_tool("query_metrics", "metrics")[0]],
            "changes": [fake_tool("list_deploys", "git")[0]],
        }
        inv = GraphInvestigator(
            engine=engine,
            llm=crashing,
            emitter=emitter,
            settings=settings,
            checkpointer=saver,  # type: ignore[arg-type]
            executor=executor,
            static_tools=tools,
        )
        with pytest.raises(RuntimeError, match="simulated worker crash"):
            await inv.investigate(incident_id)
        crashing.fail_on = None  # "restart": a fresh investigator with the same remaining script
        inv2 = GraphInvestigator(
            engine=engine,
            llm=crashing,
            emitter=emitter,
            settings=settings,
            checkpointer=saver,  # type: ignore[arg-type]
            executor=executor,
            static_tools=tools,
        )
        await inv2.investigate(incident_id)
        async with engine.connect() as conn:
            inc = await service.get_incident(conn, incident_id)
        assert inc["status"] == "resolved"
        # specialists ran once: their replies were consumed before the crash and not needed again
        assert not crashing.replies["telemetry"] and not crashing.replies["changes"]
        assert len(executor.checks) == 1
        await inv2.investigate(incident_id)  # already finished: a no-op
    finally:
        await pool.close()
        await cleanup(engine, incident_id, psycopg_url)
