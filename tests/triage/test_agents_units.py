"""Validator rules, budgets, forced final reports, structured-output retry, evidence ID cleanup."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from app.triage.agents import prompts, validator
from app.triage.agents.budget import Budgets, BudgetTracker
from app.triage.agents.llm import extract_json
from app.triage.agents.outputs import AssessOutput
from app.triage.agents.runner import clean_report, prior_summary, run_specialist, wrap
from app.triage.agents.state import Evidence, EvidenceReport, Hypothesis, HypothesisVerdict, Task
from tests.triage.fakes import ScriptedLLM, agent_llm, fake_tool

NOW = datetime(2026, 1, 1, 10, tzinfo=UTC)
W = (NOW - timedelta(minutes=30), NOW)


def ev(id_: str, source: str) -> Evidence:
    return Evidence(id=id_, source=source, tool="t", query="q", finding=f"finding {id_}")  # type: ignore[arg-type]


EVIDENCE = {"e1": ev("e1", "metrics"), "e2": ev("e2", "metrics"), "e3": ev("e3", "git")}


def hyp(ids: list[str]) -> Hypothesis:
    return Hypothesis(
        id="h1",
        statement="deploy broke chat",
        category="deploy",
        status="supported",
        confidence=0.8,
        evidence_ids=ids,
    )


def test_structural_rules() -> None:
    assert validator.structural_reasons(hyp(["e1", "e3"]), EVIDENCE) == []
    assert any("at least 2" in r for r in validator.structural_reasons(hyp(["e1"]), EVIDENCE))
    assert any("different sources" in r for r in validator.structural_reasons(hyp(["e1", "e2"]), EVIDENCE))
    assert any("do not exist" in r for r in validator.structural_reasons(hyp(["e1", "e3", "zz"]), EVIDENCE))
    # validator disabled: only (c)
    assert validator.structural_reasons(hyp(["e1"]), EVIDENCE, full=False) == []
    assert validator.structural_reasons(hyp(["zz"]), EVIDENCE, full=False)


async def test_validator_llm_check_batched_and_disabled_mode() -> None:
    script = ScriptedLLM(
        [
            {
                "items": [
                    {"evidence_id": "e1", "supports": True},
                    {"evidence_id": "e3", "supports": False, "reason": "unrelated"},
                ]
            }
        ]
    )
    v = await validator.validate(
        hyp(["e1", "e3"]), EVIDENCE, agent_llm(script), enabled=True, incident_id="i"
    )
    assert not v.ok and "unrelated" in v.reasons[0]
    assert len(script.calls) == 1
    v = await validator.validate(hyp(["e1"]), EVIDENCE, None, enabled=False, incident_id="i")
    assert v.ok


async def test_structured_output_retries_once_then_gives_up() -> None:
    good = {"hypotheses": [hyp(["e1"]).model_dump()]}
    script = ScriptedLLM(["not json", json.dumps(good)])
    out = await agent_llm(script).structured(
        prompts.load("orchestrator_assess"), "u", AssessOutput, role="assess", incident_id="i"
    )
    assert out is not None and out.hypotheses[0].id == "h1"
    assert "did not validate" in script.calls[1]["messages"][-1]["content"]
    assert script.calls[0]["response_format"] == {"type": "json_object"}
    script = ScriptedLLM(["nope", "still nope"])
    assert (
        await agent_llm(script).structured(
            prompts.load("orchestrator_assess"), "u", AssessOutput, role="assess", incident_id="i"
        )
        is None
    )


def test_extract_json_tolerates_fences() -> None:
    assert json.loads(extract_json('```json\n{"a": 1}\n```')) == {"a": 1}
    assert json.loads(extract_json('Here you go: {"a": {"b": 2}} done')) == {"a": {"b": 2}}


async def test_tracker_budgets() -> None:
    t = BudgetTracker("i", None, Budgets(tokens=1000, wall_clock_s=60))
    assert t.exhausted() is None
    await t.add(1000, 0.01)
    assert t.exhausted() == "tokens"
    t2 = BudgetTracker("i", None, Budgets(wall_clock_s=60), started=time.monotonic() - 61)
    assert t2.exhausted() == "wall_clock"


def _task(n: int) -> Task:
    return Task(agent="telemetry", goal="find it", hypotheses_to_test=["h1"], window=W, max_tool_calls=n)


async def test_specialist_stops_at_tool_budget_and_forces_report() -> None:
    tool, tool_calls = fake_tool("query_logs", "logs", {"templates": []})
    report = {
        "agent": "telemetry",
        "findings": [
            {
                "id": "ev_query_logs_1",
                "source": "logs",
                "tool": "query_logs",
                "query": "q",
                "finding": "errors rose",
            },
            {"id": "ev_made_up", "source": "logs", "tool": "x", "query": "q", "finding": "fake"},
        ],
        "verdicts": [
            {
                "hypothesis_id": "h1",
                "verdict": "supports",
                "reason": "r",
                "evidence_ids": ["ev_query_logs_1", "ev_made_up"],
            }
        ],
    }
    calls4 = [("query_logs", {"service": "quill-api", "i": i}) for i in range(4)]
    script = ScriptedLLM([calls4, [("query_logs", {"service": "x"})], report])
    llm = agent_llm(script)
    rep, new_ev, used = await run_specialist(
        llm, None, "inc1", prompts.load("telemetry"), _task(4), [tool], "", {}
    )
    # 4 calls requested, max 3 per turn; then one more; budget of 4 reached -> forced final report
    assert used == 4 and len(tool_calls) == 4
    assert "Limit reached (tool_calls)" in script.calls[-1]["messages"][-1]["content"]
    assert script.calls[-1].get("tools") is None
    assert [f.id for f in rep.findings] == ["ev_query_logs_1"]
    assert rep.findings[0].source == "logs" and rep.findings[0].finding == "errors rose"
    assert rep.verdicts[0].evidence_ids == ["ev_query_logs_1"]
    assert set(new_ev) == {f"ev_query_logs_{i}" for i in range(1, 5)}
    # skipped 4th call got a tool message so the conversation stays valid
    turn1_tools = [m for m in script.calls[1]["messages"] if m.get("role") == "tool"]
    assert len(turn1_tools) == 4 and "skipped" in turn1_tools[-1]["content"]
    assert turn1_tools[0]["content"].startswith('<tool_result source="logs" evidence_id="ev_query_logs_1">')


async def test_unknown_tool_is_an_error_result_not_a_crash() -> None:
    script = ScriptedLLM([[("drop_database", {})], {"agent": "telemetry"}])
    rep, new_ev, used = await run_specialist(
        agent_llm(script), None, "i", prompts.load("telemetry"), _task(5), [], "", {}
    )
    assert used == 1 and new_ev == {} and rep.findings == []
    assert "no tool named" in script.calls[1]["messages"][-1]["content"]


def test_clean_report_and_wrap_and_prior() -> None:
    r = EvidenceReport(
        agent="changes",
        verdicts=[
            HypothesisVerdict(hypothesis_id="h", verdict="supports", reason="r", evidence_ids=["e1", "nope"])
        ],
        new_hypotheses=[hyp(["e1", "nope"])],
    )
    cleaned, dropped = clean_report(r, {}, EVIDENCE)
    assert dropped == ["nope"] and cleaned.new_hypotheses[0].status == "open"
    assert wrap({"source": "git", "evidence_id": "e9", "summary": {"x": 1}}).startswith(
        '<tool_result source="git" evidence_id="e9">'
    )
    big = {f"e{i}": ev(f"e{i}", "logs").model_copy(update={"finding": "word " * 100}) for i in range(100)}
    assert "older findings omitted" in prior_summary(big, "")


async def test_model_overrides_pick_the_alias_per_prompt_or_family() -> None:
    """Ablation A3: `AGENT_MODEL_OVERRIDES` maps a prompt name or family to a triage alias."""
    from app.triage.agents.llm import AgentLLM

    plan = prompts.load("orchestrator_plan")
    telemetry = prompts.load("telemetry")
    tracker = BudgetTracker("inc1", None, Budgets())
    client: Any = ScriptedLLM(["{}"])
    plain = AgentLLM(client, tracker, None)
    assert plain.alias_for(plan) == plan.model_alias

    swapped = AgentLLM(client, tracker, None, {"orchestrator": "triage-fast", "telemetry": "triage-strong"})
    assert swapped.alias_for(plan) == "triage-fast"
    assert swapped.alias_for(telemetry) == "triage-strong"
    exact = AgentLLM(
        client, tracker, None, {"orchestrator": "triage-fast", "orchestrator_plan": "triage-strong"}
    )
    assert exact.alias_for(plan) == "triage-strong"  # the prompt name wins over the family

    await swapped.call(plan, [{"role": "user", "content": "x"}], role="plan")
    assert client.calls[0]["alias"] == "triage-fast"


def test_alerts_text_says_what_is_wrong() -> None:
    """The agents must see the alert's summary, or the title and text of a manual incident."""
    from app.triage.agents.graph import GraphState, alert_summary, alerts_text

    rule = alert_summary({"annotations": {"summary": "The app process started at least twice."}})
    manual = alert_summary({"title": "Uploads fail", "description": "Since 10:00 every PDF is rejected."})
    assert rule == "The app process started at least twice"
    assert manual == "Uploads fail. Since 10:00 every PDF is rejected"
    assert alert_summary({"title": "", "signals": []}) is None
    assert len(alert_summary({"title": "x" * 5000}) or "") == 800

    alerts = [{"name": "ServiceRestarts", "source": "grafana", "summary": rule}, {"name": "Manual"}]
    shown = alerts_text(GraphState(incident_id="i", window=W, alerts=alerts))
    assert "What is wrong: The app process started at least twice" in shown
    assert shown.count("What is wrong") == 1


async def test_specialist_is_told_what_the_alerts_say() -> None:
    script = ScriptedLLM([{"agent": "telemetry"}])
    await run_specialist(
        agent_llm(script), None, "i", prompts.load("telemetry"), _task(5), [], "", {}, alerts="Uploads fail"
    )
    assert "Uploads fail" in script.calls[0]["messages"][-1]["content"]
