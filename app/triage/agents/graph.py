# pyright: reportArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportMissingTypeStubs=false, reportUnknownLambdaType=false
"""The investigation graph (spec section 9): one `StateGraph` over `IncidentState`.

intake → recall → plan → (Send) telemetry | changes → assess → decide → validate / plan / conclude
→ propose → request_approval → await_approval (interrupt) → execute → verify → postmortem.
With `AGENT_MODE=single`: intake → recall → single → decide → validate → conclude → same tail.

The LLM never calls the executor: `propose` and `execute` are code nodes using `ExecutorPort`.
Edges out of `decide`, `validate`, `conclude`, `propose`, `await_approval` and `verify` are the
`route_*` functions below, each unit-tested branch by branch.
"""

# No `from __future__ import annotations`: LangGraph reads the state's Annotated reducers at runtime.

import json
import operator
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt
from opentelemetry import trace
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.ids import new_id
from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.triage.agents import prompts, validator
from app.triage.agents.budget import VERIFY_MAX_S, VERIFY_POLL_S, Budgets, BudgetTracker
from app.triage.agents.llm import AgentLLM
from app.triage.agents.outputs import AssessOutput, PlanOutput, PostmortemOutput, SingleReport, VerifyOutput
from app.triage.agents.ports import KnowledgePort, NotifierPort
from app.triage.agents.runner import ToolLike, ToolLoop, clean_report, prior_summary, run_specialist
from app.triage.agents.state import (
    Evidence,
    EvidenceReport,
    Hypothesis,
    IncidentDecision,
    IncidentState,
    ProposedAction,
    Task,
)
from app.triage.api import service
from app.triage.contracts import ExecutorPort, proposal_hash
from app.triage.events import StepEmitter

log = get_logger(__name__)
tracer = trace.get_tracer("app.triage.agents")

SUPPORT_THRESHOLD = 0.75
PROPOSAL_TTL = timedelta(minutes=30)
MAX_PROPOSALS = 2  # the first plus "max one more proposal per incident"
WINDOW_LEAD = timedelta(minutes=30)
ALERT_SUMMARY_MAX_CHARS = 800
HOST_SETTING_PREFIX = "env:"  # config records of settings saved on the host (app/quill_ops/boot.py)
CHANGE_CATEGORIES = frozenset({"deploy", "config", "prompt"})
CHANGE_SOURCES = frozenset({"git", "config", "flags", "migrations", "containers"})
UNRECORDED_CHANGE_CAP = 0.5


def merge_evidence(a: dict[str, Evidence], b: dict[str, Evidence]) -> dict[str, Evidence]:
    return {**a, **b}


def larger(a: int, b: int) -> int:
    return max(a, b)


class GraphState(IncidentState):
    """`IncidentState` plus reducers for parallel specialists and the graph's bookkeeping."""

    evidence: Annotated[dict[str, Evidence], merge_evidence] = Field(default_factory=dict)
    reports: Annotated[list[EvidenceReport], operator.add] = Field(default_factory=list)
    tool_calls: Annotated[int, operator.add] = 0
    tokens_used: Annotated[int, larger] = 0
    tasks: list[Task] = Field(default_factory=list)
    assessed: int = 0
    route: str = ""
    validated: list[str] = Field(default_factory=list)
    validation_failures: dict[str, int] = Field(default_factory=dict)
    validator_feedback: list[str] = Field(default_factory=list)
    policy_feedback: list[str] = Field(default_factory=list)
    reject_reason: str | None = None
    proposals_made: int = 0
    verify_cycles: int = 0
    action_at: datetime | None = None
    stop_reason: str | None = None
    suggested_checks: list[str] = Field(default_factory=list)


@dataclass
class AgentDeps:
    engine: AsyncEngine
    llm: AgentLLM
    emitter: StepEmitter
    budgets: Budgets
    tracker: BudgetTracker
    tools: dict[str, Sequence[ToolLike]]
    agent_mode: Literal["multi", "single"] = "multi"
    knowledge_enabled: bool = True
    validator_enabled: bool = True
    executor: ExecutorPort | None = None
    knowledge: KnowledgePort | None = None
    notifier: NotifierPort | None = None
    recall_exclude_family: str | None = None
    verify_poll_s: float = VERIFY_POLL_S
    verify_max_s: float = VERIFY_MAX_S
    sleep: Callable[[float], Awaitable[None]] | None = None
    extra: dict[str, Any] = field(default_factory=lambda: dict[str, Any]())


# ---------------------------------------------------------------- helpers


def best_hypothesis(hypotheses: Sequence[Hypothesis]) -> Hypothesis | None:
    live = [h for h in hypotheses if h.status != "refuted"]
    if not live:
        return None
    return max(live, key=lambda h: (h.status == "supported", h.confidence))


def hypotheses_text(hypotheses: Sequence[Hypothesis]) -> str:
    if not hypotheses:
        return ""
    return "Hypotheses:\n" + "\n".join(
        f"- {h.id} [{h.status} {h.confidence:.2f}] ({h.category}"
        + (f", {h.change_ref}" if h.change_ref else "")
        + f") {h.statement} evidence={h.evidence_ids}"
        for h in hypotheses
    )


def evidence_text(evidence: dict[str, Evidence], limit: int = 60) -> str:
    items = list(evidence.values())[-limit:]
    return "\n".join(f"- {e.id} ({e.source}/{e.tool}) {e.finding}" for e in items) or "(none)"


def alert_summary(payload: Mapping[str, Any]) -> str | None:
    """What an alert says is wrong: the rule's summary, or the title and text of a manual incident."""
    annotations = payload.get("annotations") or {}
    parts = [annotations.get("summary") or payload.get("title"), payload.get("description")]
    said = ". ".join(str(p).strip().rstrip(".") for p in parts if p and str(p).strip())
    return said[:ALERT_SUMMARY_MAX_CHARS] or None


def alerts_text(state: GraphState) -> str:
    lines = [
        f"- {a.get('name')} [{a.get('source')}, {a.get('severity')}] starts_at={a.get('starts_at')} labels={a.get('labels')}"
        + (f"\n  What is wrong: {a['summary']}" if a.get("summary") else "")
        for a in state.alerts
    ]
    if state.anomaly_signals:
        lines.append("Anomaly signals (ranked): " + json.dumps(state.anomaly_signals[:5], default=str))
    return "\n".join(lines) or "(none)"


def targets_host_setting(proposal: ProposedAction) -> bool:
    """A setting saved on the host: only an operator can change it, so no action may be proposed."""
    return str(proposal.params.get("key", "")).startswith(HOST_SETTING_PREFIX)


def window_text(state: GraphState) -> str:
    return f"{state.window[0].isoformat()} to {state.window[1].isoformat()}"


def keep_existing_ids(h: Hypothesis, evidence: dict[str, Evidence]) -> Hypothesis:
    return h.model_copy(update={"evidence_ids": [e for e in dict.fromkeys(h.evidence_ids) if e in evidence]})


def cap_unrecorded_change(h: Hypothesis, evidence: dict[str, Evidence]) -> Hypothesis:
    """An open theory that blames a change nobody recorded must not outrank one that has evidence."""
    if h.status != "open" or h.category not in CHANGE_CATEGORIES or h.confidence <= UNRECORDED_CHANGE_CAP:
        return h
    if any(evidence[e].source in CHANGE_SOURCES for e in h.evidence_ids if e in evidence):
        return h
    return h.model_copy(update={"confidence": UNRECORDED_CHANGE_CAP})


def merge_hypotheses(
    old: Sequence[Hypothesis], new: Sequence[Hypothesis], evidence: dict[str, Evidence]
) -> list[Hypothesis]:
    """New versions replace old ones by ID; hypotheses the model left out are kept unchanged."""
    by_id = {h.id: h for h in old}
    for h in new:
        by_id[h.id] = cap_unrecorded_change(keep_existing_ids(h, evidence), evidence)
    return list(by_id.values())


# ---------------------------------------------------------------- routing (unit-tested)


def route_after_plan(state: GraphState) -> list[Send] | str:
    if not state.tasks:
        return "assess"
    return [Send(t.agent, state.model_copy(update={"tasks": [t]})) for t in state.tasks]


def route_after_decide(state: GraphState) -> str:
    return state.route  # "validate" | "plan" | "conclude"


def route_after_validate(state: GraphState) -> str:
    return state.route  # "decide" | "assess"


def route_after_conclude(state: GraphState) -> str:
    return state.route  # "propose" | "postmortem"


def route_after_propose(state: GraphState) -> str:
    return state.route  # "request_approval" | "conclude" | "postmortem"


def route_after_approval(state: GraphState) -> str:
    return state.route  # "execute" | "conclude" | "postmortem"


def route_after_verify(state: GraphState) -> str:
    return state.route  # "postmortem" | "plan" | "propose"


def decide_route(
    state: GraphState, budgets: Budgets, exhausted: str | None, validator_enabled: bool
) -> dict[str, Any]:
    """The `decide` node's pure logic.

    A spent budget stops the investigation, but a supported answer still gets its one evidence check:
    without it the incident could only end as inconclusive, however good the answer is.
    """
    top = best_hypothesis(state.hypotheses)
    ready = top is not None and top.status == "supported" and top.confidence >= SUPPORT_THRESHOLD
    checked = top is not None and top.id in state.validated
    if exhausted:
        stop = f"budget:{exhausted}"
        if ready and not checked and not state.validation_failures:
            return {"route": "validate", "stop_reason": stop}
        return {"route": "conclude", "stop_reason": stop}
    if ready:
        return {"route": "conclude" if checked else "validate"}
    if state.round + 1 < budgets.rounds:
        return {"route": "plan", "round": state.round + 1}
    return {"route": "conclude", "stop_reason": "rounds"}


def verify_route(state: GraphState, verdict: str, budgets: Budgets) -> dict[str, Any]:
    """The `verify` node's routing: recovered → postmortem; worse → undo; not recovered → one more cycle."""
    if verdict == "recovered":
        return {"verified": "recovered", "route": "postmortem"}
    if verdict == "worse":
        undo = state.decision.proposal.undo if state.decision and state.decision.proposal else None
        if undo and state.proposals_made < MAX_PROPOSALS and "action" in undo:
            decision = state.decision.model_copy(  # type: ignore[union-attr]
                update={
                    "proposal": ProposedAction(
                        action=undo["action"],
                        params=dict(undo.get("params") or {}),
                        expected_effect="Undo the previous action, which made things worse",
                        risk="medium",
                    )
                }
            )
            return {"verified": "worse", "route": "propose", "decision": decision}
        return {"verified": "worse", "route": "postmortem"}
    if state.verify_cycles == 0:
        return {
            "verified": "not_recovered",
            "route": "plan",
            "verify_cycles": 1,
            "round": max(0, budgets.rounds - 1),
            "validated": [],
        }
    return {"verified": "not_recovered", "route": "postmortem"}


# ---------------------------------------------------------------- graph


def build_graph(deps: AgentDeps) -> StateGraph[GraphState]:
    emit = deps.emitter.emit

    def node(
        name: str, agent: str = "orchestrator"
    ) -> Callable[
        [Callable[[GraphState], Awaitable[dict[str, Any]]]], Callable[[GraphState], Awaitable[dict[str, Any]]]
    ]:
        def wrap(
            fn: Callable[[GraphState], Awaitable[dict[str, Any]]],
        ) -> Callable[[GraphState], Awaitable[dict[str, Any]]]:
            async def run(state: GraphState) -> dict[str, Any]:
                started = time.perf_counter()
                with tracer.start_as_current_span(f"agent.node/{name}") as span:
                    span.set_attribute("incident_id", state.incident_id)
                    if name != "await_approval":
                        await emit(
                            state.incident_id, agent, "node_start", {"node": name, "round": state.round}
                        )  # type: ignore[arg-type]
                    out = await fn(state)
                    out.setdefault("tokens_used", deps.tracker.tokens)
                    if name != "await_approval":
                        await emit(
                            state.incident_id,
                            agent,
                            "node_end",
                            {"node": name, "route": out.get("route")},  # type: ignore[arg-type]
                            latency_ms=int((time.perf_counter() - started) * 1000),
                        )
                return out

            run.__name__ = name
            return run

        return wrap

    async def set_status(incident_id: str, status: str, **extra: Any) -> None:
        async with deps.engine.begin() as conn:
            await service.set_incident_status(conn, incident_id, status)
        await deps.emitter.status(incident_id, status, **extra)
        if deps.notifier is not None:
            try:
                await deps.notifier.incident_update(incident_id, f"status: {status}")
            except Exception as exc:  # Slack is best effort
                log.warning("notifier_failed", error_type=type(exc).__name__)

    async def save_hypotheses(state: GraphState, hypotheses: list[Hypothesis]) -> None:
        old = {h.id: h for h in state.hypotheses}
        async with deps.engine.begin() as conn:
            await service.upsert_hypotheses(
                conn, state.incident_id, state.round, [h.model_dump() for h in hypotheses]
            )
        for h in hypotheses:
            if old.get(h.id) != h:
                await emit(
                    state.incident_id, "orchestrator", "hypothesis", {**h.model_dump(), "round": state.round}
                )

    # ------------------------------------------------------------ intake / recall
    @node("intake")
    async def intake(state: GraphState) -> dict[str, Any]:
        async with deps.engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT name, source, labels, starts_at, payload FROM triage.alerts WHERE incident_id = :i "
                        "ORDER BY starts_at"
                    ),
                    {"i": state.incident_id},
                )
            ).all()
        alerts: list[dict[str, Any]] = []
        anomaly: list[dict[str, Any]] = []
        for name, source, labels, starts_at, payload in rows:
            p = payload if isinstance(payload, dict) else json.loads(payload or "{}")
            labels = labels if isinstance(labels, dict) else json.loads(labels or "{}")
            alerts.append(
                {
                    "name": name,
                    "source": source,
                    "labels": labels,
                    "starts_at": starts_at.isoformat(),
                    "severity": labels.get("severity"),
                    "summary": alert_summary(p),
                }
            )
            if source == "anomaly":
                anomaly.extend(
                    sorted(p.get("signals", []), key=lambda s: abs(float(s.get("z", 0))), reverse=True)
                )
        first = rows[0][3] if rows else state.window[0] + WINDOW_LEAD
        window = (first - WINDOW_LEAD, datetime.now(UTC))
        await set_status(state.incident_id, "investigating")
        return {"alerts": alerts, "anomaly_signals": anomaly[:12], "window": window}

    @node("recall")
    async def recall(state: GraphState) -> dict[str, Any]:
        if not deps.knowledge_enabled or deps.knowledge is None:
            return {"recalled": []}
        templates: list[str] = []
        query_logs = next((t for t in deps.tools.get("telemetry", ()) if t.name == "query_logs"), None)
        if query_logs is not None:
            try:
                from app.triage.agents.runner import content_text, parse_tool_result

                res = parse_tool_result(
                    content_text(
                        await query_logs.ainvoke(
                            {
                                "service": "quill-api",
                                "logql": None,
                                "start": state.window[0].isoformat(),
                                "end": state.window[1].isoformat(),
                                "level": "warning",
                            }
                        )
                    )
                )
                templates = [t["template"] for t in (res.get("summary") or {}).get("templates", [])[:3]]
            except Exception as exc:
                log.warning("recall_logs_failed", error_type=type(exc).__name__)
        query = " ".join(
            [
                *(f"{a['name']} {a.get('summary') or ''}".strip() for a in state.alerts),
                *(str(s.get("name")) for s in state.anomaly_signals[:5]),
                *templates,
            ]
        )
        past = await deps.knowledge.search_past_incidents(query, 4, exclude_family=deps.recall_exclude_family)
        runbooks = await deps.knowledge.search_runbooks(query, 4)
        recalled = [h.model_dump() for h in [*past, *runbooks]]
        await emit(
            state.incident_id,
            "orchestrator",
            "message",
            {"recalled": [{"kind": r["kind"], "title": r["title"], "score": r["score"]} for r in recalled]},
        )
        return {"recalled": recalled}

    # ------------------------------------------------------------ plan / specialists / assess
    @node("plan")
    async def plan(state: GraphState) -> dict[str, Any]:
        recalled = (
            "\n".join(f"- [{r['kind']}] {r['title']}: {r['text_excerpt'][:300]}" for r in state.recalled[:6])
            or "(none)"
        )
        user = (
            f"Incident {state.incident_id}, round {state.round} of {deps.budgets.rounds - 1}.\n"
            f"Investigation window: {window_text(state)}\n\nAlerts:\n{alerts_text(state)}\n\n"
            f"Recalled past incidents and runbooks:\n{recalled}\n\n{hypotheses_text(state.hypotheses) or 'No hypotheses yet.'}\n\n"
            f"Evidence so far:\n{evidence_text(state.evidence)}\n\n"
            f"Specialists suggested: {json.dumps(state.suggested_checks[-6:])}\n"
            + (
                "Write exactly one task for each specialist (telemetry and changes)."
                if state.round == 0
                else "Write follow-up tasks only for specialists whose checks separate the remaining hypotheses."
            )
        )
        out = await deps.llm.structured(
            prompts.load("orchestrator_plan"), user, PlanOutput, role="plan", incident_id=state.incident_id
        )
        tasks_hyp: dict[str, list[str]] = {}
        if out is None:
            specs: list[tuple[str, str, list[str]]] = (
                [
                    ("telemetry", "Find which signals changed and when", []),
                    ("changes", "List changes before the first alert", []),
                ]
                if state.round == 0
                else []
            )
            hypotheses = list(state.hypotheses)
        else:
            if out.thought:
                await emit(state.incident_id, "orchestrator", "thought", {"text": out.thought[:500]})
            hypotheses = merge_hypotheses(state.hypotheses, out.hypotheses, state.evidence)
            specs = [(t.agent, t.goal, t.must_check) for t in out.tasks]
            by_agent = {s[0] for s in specs}
            if state.round == 0:
                for agent, goal in (
                    ("telemetry", "Find which signals changed and when"),
                    ("changes", "List changes before the first alert"),
                ):
                    if agent not in by_agent:
                        specs.append((agent, goal, []))
            tasks_hyp = {t.agent: t.hypotheses_to_test for t in out.tasks}
        seen: set[str] = set()
        tasks: list[Task] = []
        for agent, goal, must in specs:
            if agent in seen:
                continue
            seen.add(agent)
            tasks.append(
                Task(
                    agent=agent,  # type: ignore[arg-type]
                    goal=goal,
                    hypotheses_to_test=tasks_hyp.get(agent) or [h.id for h in hypotheses],
                    window=state.window,
                    must_check=must,
                    max_tool_calls=deps.budgets.calls_for(agent),
                )
            )
        await save_hypotheses(state, hypotheses)
        for t in tasks:
            await emit(state.incident_id, "orchestrator", "message", {"task": t.model_dump(mode="json")})
        return {"hypotheses": hypotheses, "tasks": tasks}

    def specialist(
        agent: Literal["telemetry", "changes"],
    ) -> Callable[[GraphState], Awaitable[dict[str, Any]]]:
        @node(agent, agent)
        async def run(state: GraphState) -> dict[str, Any]:
            task = state.tasks[0]
            report, new_ev, calls = await run_specialist(
                deps.llm,
                deps.emitter,
                state.incident_id,
                prompts.load(agent),
                task,
                deps.tools.get(agent, ()),
                prior_summary(state.evidence, hypotheses_text(state.hypotheses)),
                state.evidence,
                alerts=alerts_text(state),
            )
            await emit(
                state.incident_id,
                agent,
                "message",
                {
                    "report": {
                        "findings": len(report.findings),
                        "verdicts": [v.model_dump() for v in report.verdicts],
                        "suspicious_content": report.suspicious_content,
                    }
                },
            )
            return {"reports": [report], "evidence": new_ev, "tool_calls": calls}

        return run

    @node("assess")
    async def assess(state: GraphState) -> dict[str, Any]:
        new_reports = state.reports[state.assessed :]
        reports_json = json.dumps(
            [r.model_dump(mode="json", exclude={"findings"}) for r in new_reports], default=str
        )[:12000]
        user = (
            f"Incident {state.incident_id}, round {state.round}. Window {window_text(state)}.\nAlerts:\n{alerts_text(state)}\n\n"
            f"{hypotheses_text(state.hypotheses)}\n\nEvidence (all valid IDs):\n{evidence_text(state.evidence)}\n\n"
            f"New specialist reports (verdicts and proposals):\n{reports_json}\n"
            + (
                "\nValidator feedback on the top hypothesis (fix this):\n- "
                + "\n- ".join(state.validator_feedback)
                if state.validator_feedback
                else ""
            )
        )
        out = await deps.llm.structured(
            prompts.load("orchestrator_assess"),
            user,
            AssessOutput,
            role="assess",
            incident_id=state.incident_id,
        )
        hypotheses = list(state.hypotheses)
        if out is not None:
            if out.thought:
                await emit(state.incident_id, "orchestrator", "thought", {"text": out.thought[:500]})
            hypotheses = merge_hypotheses(state.hypotheses, out.hypotheses, state.evidence)
        await save_hypotheses(state, hypotheses)
        checks = [c for r in new_reports for c in r.suggested_next_checks]
        return {
            "hypotheses": hypotheses,
            "assessed": len(state.reports),
            "validator_feedback": [],
            "suggested_checks": [*state.suggested_checks, *checks][-12:],
        }

    # ------------------------------------------------------------ single agent
    @node("single", "single")
    async def single(state: GraphState) -> dict[str, Any]:
        tools = [*deps.tools.get("telemetry", ()), *deps.tools.get("changes", ())]
        loop = ToolLoop(deps.llm, deps.emitter, state.incident_id, "single", tools)
        user = (
            f"Incident {state.incident_id}. Investigation window: {window_text(state)}\n\nAlerts:\n{alerts_text(state)}\n\n"
            + (
                "Recalled:\n"
                + "\n".join(f"- {r['title']}: {r['text_excerpt'][:300]}" for r in state.recalled[:6])
                if state.recalled
                else ""
            )
        )
        res = await loop.run(
            prompts.load("single_agent"),
            user,
            SingleReport,
            max_tool_calls=deps.budgets.single_calls,
            role="single",
        )
        try:
            from app.triage.agents.llm import extract_json

            report = SingleReport.model_validate_json(extract_json(res.content))
        except ValueError:
            report = (
                await deps.llm.structured(
                    prompts.load("single_agent"),
                    f"Reformat this as the JSON report:\n{res.content[:6000]}",
                    SingleReport,
                    role="single_report",
                    incident_id=state.incident_id,
                    agent="single",
                )
                or SingleReport()
            )
        evidence = {**state.evidence, **res.evidence}
        er = EvidenceReport(agent="telemetry", findings=report.findings, new_hypotheses=report.hypotheses)
        er, _ = clean_report(er, res.evidence, state.evidence)
        hypotheses = [keep_existing_ids(h, evidence) for h in report.hypotheses]
        await save_hypotheses(state, hypotheses)
        return {"hypotheses": hypotheses, "evidence": res.evidence, "tool_calls": res.tool_calls}

    # ------------------------------------------------------------ decide / validate
    @node("decide")
    async def decide(state: GraphState) -> dict[str, Any]:
        budgets = (
            deps.budgets if deps.agent_mode == "multi" else Budgets(**{**deps.budgets.__dict__, "rounds": 1})
        )
        return decide_route(state, budgets, deps.tracker.exhausted(), deps.validator_enabled)

    @node("validate")
    async def validate(state: GraphState) -> dict[str, Any]:
        top = best_hypothesis(state.hypotheses)
        if top is None:
            return {"route": "decide"}
        verdict = await validator.validate(
            top, state.evidence, deps.llm, enabled=deps.validator_enabled, incident_id=state.incident_id
        )
        await emit(
            state.incident_id,
            "orchestrator",
            "message",
            {"validator": {"hypothesis_id": top.id, "ok": verdict.ok, "reasons": verdict.reasons}},
        )
        if verdict.ok:
            return {"validated": [*state.validated, top.id], "route": "decide"}
        failures = dict(state.validation_failures)
        failures[top.id] = failures.get(top.id, 0) + 1
        if failures[top.id] == 1 and deps.agent_mode == "multi" and not deps.tracker.exhausted():
            return {"validation_failures": failures, "validator_feedback": verdict.reasons, "route": "assess"}
        demoted = [
            h.model_copy(update={"status": "open", "confidence": min(h.confidence, 0.6)})
            if h.id == top.id
            else h
            for h in state.hypotheses
        ]
        await save_hypotheses(state, demoted)
        return {"validation_failures": failures, "hypotheses": demoted, "route": "decide"}

    # ------------------------------------------------------------ conclude / propose / approval
    @node("conclude")
    async def conclude(state: GraphState) -> dict[str, Any]:
        top = best_hypothesis(state.hypotheses)
        diagnosed = top is not None and top.id in state.validated and top.status == "supported"
        feedback = ""
        if state.policy_feedback:
            feedback += "\nThe executor's policies rejected the previous proposal: " + "; ".join(
                state.policy_feedback
            )
        if state.reject_reason:
            feedback += f"\nA human rejected the previous proposal: {state.reject_reason}"
        if state.proposals_made >= MAX_PROPOSALS:
            feedback += "\nNo more proposals are allowed for this incident: set proposal to null."
        user = (
            f"Incident {state.incident_id}. Window {window_text(state)}.\nAlerts:\n{alerts_text(state)}\n\n"
            f"{hypotheses_text(state.hypotheses)}\n"
            f"Hypotheses that passed validation: {state.validated or 'none'}"
            f" -> outcome must be {'diagnosed' if diagnosed else 'inconclusive'}.\n"
            + (f"Stopped early because of {state.stop_reason}.\n" if state.stop_reason else "")
            + f"\nEvidence:\n{evidence_text(state.evidence)}\n{feedback}"
        )
        out = await deps.llm.structured(
            prompts.load("orchestrator_conclude"),
            user,
            IncidentDecision,
            role="conclude",
            incident_id=state.incident_id,
        )
        by_id = {h.id: h for h in state.hypotheses}
        if out is None:
            out = IncidentDecision(
                outcome="inconclusive",
                summary="The investigation could not reach a decision.",
                no_action_reason="no decision",
            )
        ranked = [by_id[h.id] for h in out.ranked if h.id in by_id][:3]
        if not ranked:
            ranked = sorted(
                (h for h in state.hypotheses if h.status != "refuted"), key=lambda h: -h.confidence
            )[:3]
        if diagnosed and top is not None and ranked and ranked[0].id != top.id:
            ranked = [top, *[h for h in ranked if h.id != top.id]][:3]
        proposal = out.proposal if diagnosed and state.proposals_made < MAX_PROPOSALS else None
        if proposal is not None and targets_host_setting(proposal):
            proposal = None
        decision = IncidentDecision(
            outcome="diagnosed" if diagnosed else "inconclusive",
            ranked=ranked,
            summary=out.summary,
            proposal=proposal,
            no_action_reason=None
            if proposal
            else (out.no_action_reason or ("not diagnosed" if not diagnosed else "no safe action")),
        )
        async with deps.engine.begin() as conn:
            await service.store_decision(conn, state.incident_id, decision.model_dump(mode="json"))
        await emit(
            state.incident_id, "orchestrator", "message", {"decision": decision.model_dump(mode="json")}
        )
        METRICS.record(
            "triage_diagnosis", deps.tracker.elapsed_s(), agent_mode=deps.agent_mode, outcome=decision.outcome
        )
        route = "propose" if proposal is not None and deps.executor is not None else "postmortem"
        return {
            "decision": decision,
            "route": route,
            "policy_feedback": [] if route == "propose" else state.policy_feedback,
        }

    @node("propose")
    async def propose(state: GraphState) -> dict[str, Any]:
        assert_proposal = state.decision.proposal if state.decision else None
        if assert_proposal is None or deps.executor is None:
            return {"route": "postmortem"}
        p = assert_proposal
        action = str(p.action.value if hasattr(p.action, "value") else p.action)
        check = await deps.executor.check(state.incident_id, action, p.params)
        pid = f"prop_{new_id().replace('-', '')[:16]}"
        h = proposal_hash(state.incident_id, action, p.params)
        status = "awaiting_approval" if check.allowed else "rejected_by_policy"
        now = datetime.now(UTC)
        row = {
            "id": pid,
            "action": action,
            "params": p.params,
            "hash": h,
            "risk": p.risk,
            "rationale": f"{p.expected_effect} | {state.decision.summary if state.decision else ''}"[:2000],
            "undo": p.undo,
            "policy_result": check.model_dump(),
            "status": status,
            "created_at": now,
            "expires_at": now + PROPOSAL_TTL,
        }
        async with deps.engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO triage.proposals (id, incident_id, action, params, hash, risk, rationale, undo, policy_result, "
                    "status, created_at, expires_at) VALUES (:id, :iid, :a, CAST(:p AS JSONB), :h, :r, :ra, CAST(:u AS JSONB), "
                    "CAST(:pr AS JSONB), :s, :c, :e)"
                ),
                {
                    "id": pid,
                    "iid": state.incident_id,
                    "a": action,
                    "p": json.dumps(p.params),
                    "h": h,
                    "r": p.risk,
                    "ra": row["rationale"],
                    "u": json.dumps(p.undo) if p.undo is not None else None,
                    "pr": json.dumps(row["policy_result"]),
                    "s": status,
                    "c": now,
                    "e": row["expires_at"],
                },
            )
        made = state.proposals_made + 1
        if check.allowed:
            return {"proposal_id": pid, "proposals_made": made, "route": "request_approval"}
        await emit(state.incident_id, "orchestrator", "proposal", service.public_proposal(row))
        if not state.policy_feedback and made < MAX_PROPOSALS:
            return {
                "proposals_made": made,
                "policy_feedback": [*check.reasons, *check.details.values()],
                "route": "conclude",
            }
        return {"proposals_made": made, "route": "postmortem"}

    @node("request_approval")
    async def request_approval(state: GraphState) -> dict[str, Any]:
        async with deps.engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        text(
                            "SELECT id, action, params, hash, risk, rationale, undo, policy_result, status, created_at, expires_at "
                            "FROM triage.proposals WHERE id = :id"
                        ),
                        {"id": state.proposal_id},
                    )
                )
                .mappings()
                .one()
            )
        public = service.public_proposal(row)
        await emit(state.incident_id, "orchestrator", "proposal", public)
        await set_status(state.incident_id, "awaiting_approval")
        if deps.notifier is not None:
            try:
                await deps.notifier.approval_request(state.incident_id, public)
            except Exception as exc:
                log.warning("notifier_failed", error_type=type(exc).__name__)
        return {}

    async def await_approval(state: GraphState) -> dict[str, Any]:
        # Only the interrupt lives here: a node re-runs from its start when resumed.
        payload: dict[str, Any] = interrupt({"proposal_id": state.proposal_id})
        decision = str(payload.get("decision", ""))
        if decision == "approve":
            return {"approval": payload, "route": "execute"}
        if decision == "reject":
            return {
                "approval": payload,
                "reject_reason": str(payload.get("reason") or "rejected"),
                "route": "conclude",
            }
        # expired (or anything else): no action
        dec = (
            state.decision.model_copy(
                update={"no_action_reason": f"proposal {decision or 'expired'} without approval"}
            )
            if state.decision
            else None
        )
        return {"approval": payload, "decision": dec, "route": "postmortem"}

    # ------------------------------------------------------------ execute / verify
    @node("execute", "executor")
    async def execute(state: GraphState) -> dict[str, Any]:
        if deps.executor is None or not state.proposal_id or not state.approval:
            return {"route": "postmortem"}
        await set_status(state.incident_id, "remediating")
        async with deps.engine.connect() as conn:
            h = await conn.scalar(
                text("SELECT hash FROM triage.proposals WHERE id = :id"), {"id": state.proposal_id}
            )
        result = await deps.executor.run(state.proposal_id, str(h), str(state.approval.get("approval_id")))
        content = result.model_dump(mode="json")
        await emit(state.incident_id, "executor", "action", {"proposal_id": state.proposal_id, **content})
        return {"action_result": content, "action_at": datetime.now(UTC), "route": "verify"}

    @node("verify", "telemetry")
    async def verify(state: GraphState) -> dict[str, Any]:
        await set_status(state.incident_id, "verifying")
        if state.action_result and state.action_result.get("status") == "failed":
            await emit(
                state.incident_id,
                "telemetry",
                "verification",
                {"verdict": "not_recovered", "reason": "the action failed"},
            )
            return verify_route(state, "not_recovered", deps.budgets)
        sleep = deps.sleep
        if sleep is None:
            import asyncio

            sleep = asyncio.sleep
        loop = ToolLoop(
            deps.llm, deps.emitter, state.incident_id, "telemetry", deps.tools.get("telemetry", ())
        )
        started = time.monotonic()
        verdict = "not_recovered"
        evidence: dict[str, Evidence] = {}
        action_at = state.action_at or datetime.now(UTC)
        while True:
            await sleep(deps.verify_poll_s)
            user = (
                f"Incident {state.incident_id}. Alerts:\n{alerts_text(state)}\nAction taken at {action_at.isoformat()}: "
                f"{json.dumps(state.decision.proposal.model_dump(mode='json') if state.decision and state.decision.proposal else {})}\n"
                f"Baseline window: {(state.window[0]).isoformat()} to {(state.window[0] + WINDOW_LEAD).isoformat()}; "
                f"now: {datetime.now(UTC).isoformat()}. Compare the triggering signals with the baseline."
            )
            res = await loop.run(
                prompts.load("verify"), user, VerifyOutput, max_tool_calls=4, role="verify", wall_s=120
            )
            evidence.update(res.evidence)
            try:
                from app.triage.agents.llm import extract_json

                out = VerifyOutput.model_validate_json(extract_json(res.content))
                verdict = out.verdict
                reason = out.reason
            except ValueError:
                verdict, reason = "not_recovered", "could not read the verification result"
            await emit(state.incident_id, "telemetry", "verification", {"verdict": verdict, "reason": reason})
            if verdict in ("recovered", "worse") or time.monotonic() - started >= deps.verify_max_s:
                break
        return {**verify_route(state, verdict, deps.budgets), "evidence": evidence}

    # ------------------------------------------------------------ postmortem
    @node("postmortem")
    async def postmortem(state: GraphState) -> dict[str, Any]:
        d = state.decision
        resolved = (
            d is not None and d.outcome == "diagnosed" and state.verified not in ("not_recovered", "worse")
        )
        user = (
            f"Incident {state.incident_id}. Window {window_text(state)}.\nAlerts:\n{alerts_text(state)}\n\n"
            f"Decision: {d.model_dump_json() if d else 'none'}\nAction result: {json.dumps(state.action_result, default=str)}\n"
            f"Verification: {state.verified}\nApproval: {json.dumps(state.approval, default=str)}\n\n"
            f"Evidence:\n{evidence_text(state.evidence, 40)}"
        )
        out = await deps.llm.structured(
            prompts.load("postmortem"),
            user,
            PostmortemOutput,
            role="postmortem",
            incident_id=state.incident_id,
        )
        markdown = (
            out.markdown
            if out
            else f"# Incident {state.incident_id}\n\n## Summary\n{d.summary if d else 'Inconclusive.'}\n"
        )
        async with deps.engine.begin() as conn:
            await service.save_postmortem(conn, state.incident_id, markdown)
        final = "resolved" if resolved else "inconclusive"
        await set_status(state.incident_id, final)
        METRICS.record("triage_incident_tokens", deps.tracker.tokens, agent_mode=deps.agent_mode)
        METRICS.record("triage_incident_cost_usd", deps.tracker.cost_usd, agent_mode=deps.agent_mode)
        # The memory item is written when a human marks the postmortem reviewed (spec section 7).
        return {"route": "end"}

    g = StateGraph(GraphState)
    g.add_node("intake", intake)
    g.add_node("recall", recall)
    g.add_node("decide", decide)
    g.add_node("validate", validate)
    g.add_node("conclude", conclude)
    g.add_node("propose", propose)
    g.add_node("request_approval", request_approval)
    g.add_node("await_approval", await_approval)
    g.add_node("execute", execute)
    g.add_node("verify", verify)
    g.add_node("postmortem", postmortem)
    g.add_edge(START, "intake")
    g.add_edge("intake", "recall")
    if deps.agent_mode == "single":
        g.add_node("single", single)
        g.add_edge("recall", "single")
        g.add_edge("single", "decide")
        g.add_conditional_edges(
            "decide", route_after_decide, {"validate": "validate", "plan": "conclude", "conclude": "conclude"}
        )
        g.add_conditional_edges("validate", route_after_validate, {"decide": "decide", "assess": "decide"})
        g.add_conditional_edges(
            "verify",
            route_after_verify,
            {"postmortem": "postmortem", "plan": "postmortem", "propose": "propose"},
        )
    else:
        g.add_node("plan", plan)
        g.add_node("telemetry", specialist("telemetry"))
        g.add_node("changes", specialist("changes"))
        g.add_node("assess", assess)
        g.add_edge("recall", "plan")
        g.add_conditional_edges("plan", route_after_plan, ["telemetry", "changes", "assess"])
        g.add_edge("telemetry", "assess")
        g.add_edge("changes", "assess")
        g.add_edge("assess", "decide")
        g.add_conditional_edges(
            "decide", route_after_decide, {"validate": "validate", "plan": "plan", "conclude": "conclude"}
        )
        g.add_conditional_edges("validate", route_after_validate, {"decide": "decide", "assess": "assess"})
        g.add_conditional_edges(
            "verify", route_after_verify, {"postmortem": "postmortem", "plan": "plan", "propose": "propose"}
        )
    g.add_conditional_edges(
        "conclude", route_after_conclude, {"propose": "propose", "postmortem": "postmortem"}
    )
    g.add_conditional_edges(
        "propose",
        route_after_propose,
        {"request_approval": "request_approval", "conclude": "conclude", "postmortem": "postmortem"},
    )
    g.add_edge("request_approval", "await_approval")
    g.add_conditional_edges(
        "await_approval",
        route_after_approval,
        {"execute": "execute", "conclude": "conclude", "postmortem": "postmortem"},
    )
    g.add_edge("execute", "verify")
    g.add_edge("postmortem", END)
    return g
