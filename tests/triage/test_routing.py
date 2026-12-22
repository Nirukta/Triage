"""Every branch of the conditional edges out of plan, decide and verify."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from langgraph.types import Send

from app.triage.agents.budget import Budgets
from app.triage.agents.graph import (
    GraphState,
    best_hypothesis,
    decide_route,
    merge_hypotheses,
    route_after_plan,
    targets_host_setting,
    verify_route,
)
from app.triage.agents.state import Evidence, Hypothesis, IncidentDecision, ProposedAction, Task
from app.triage.contracts import ActionName

NOW = datetime(2026, 1, 1, 10, tzinfo=UTC)
W = (NOW - timedelta(minutes=30), NOW)
B = Budgets(rounds=3)


def h(id_: str, status: str = "open", conf: float = 0.3) -> Hypothesis:
    return Hypothesis(id=id_, statement=id_, category="deploy", status=status, confidence=conf)  # type: ignore[arg-type]


def st(**kw: object) -> GraphState:
    return GraphState(incident_id="inc1", window=W, **kw)  # type: ignore[arg-type]


def test_plan_fans_out_one_send_per_task_or_goes_to_assess() -> None:
    t1 = Task(agent="telemetry", goal="g", hypotheses_to_test=[], window=W, max_tool_calls=12)
    t2 = Task(agent="changes", goal="g", hypotheses_to_test=[], window=W, max_tool_calls=10)
    sends = route_after_plan(st(tasks=[t1, t2]))
    assert isinstance(sends, list) and [s.node for s in sends] == ["telemetry", "changes"]
    assert all(isinstance(s, Send) and s.arg.tasks == [t] for s, t in zip(sends, [t1, t2], strict=True))
    assert route_after_plan(st()) == "assess"


def test_decide_budget_exhausted_concludes() -> None:
    stop = {"route": "conclude", "stop_reason": "budget:tokens"}
    assert decide_route(st(hypotheses=[h("a", "open", 0.5)]), B, "tokens", True) == stop
    supported = st(hypotheses=[h("a", "supported", 0.9)])
    assert decide_route(supported.model_copy(update={"validated": ["a"]}), B, "tokens", True) == stop


def test_decide_budget_exhausted_still_checks_a_supported_answer_once() -> None:
    s = st(hypotheses=[h("a", "supported", 0.9)])
    assert decide_route(s, B, "tokens", True) == {"route": "validate", "stop_reason": "budget:tokens"}
    failed = s.model_copy(update={"validation_failures": {"a": 1}})
    assert decide_route(failed, B, "tokens", True)["route"] == "conclude"


def test_decide_supported_goes_to_validate_then_conclude() -> None:
    s = st(hypotheses=[h("a", "supported", 0.8), h("b", "open", 0.5)])
    assert decide_route(s, B, None, True) == {"route": "validate"}
    assert decide_route(s.model_copy(update={"validated": ["a"]}), B, None, True) == {"route": "conclude"}


def test_decide_low_confidence_plans_next_round_until_rounds_run_out() -> None:
    s = st(hypotheses=[h("a", "supported", 0.6)], round=0)
    assert decide_route(s, B, None, True) == {"route": "plan", "round": 1}
    assert decide_route(s.model_copy(update={"round": 2}), B, None, True) == {
        "route": "conclude",
        "stop_reason": "rounds",
    }


def test_decide_with_no_live_hypotheses() -> None:
    assert decide_route(st(hypotheses=[h("a", "refuted")], round=2), B, None, True)["route"] == "conclude"
    assert best_hypothesis([h("a", "refuted")]) is None


def test_best_prefers_supported_over_confidence() -> None:
    assert best_hypothesis([h("a", "open", 0.9), h("b", "supported", 0.76)]).id == "b"  # type: ignore[union-attr]


def _decision(undo: dict[str, object] | None) -> IncidentDecision:
    return IncidentDecision(
        outcome="diagnosed",
        ranked=[],
        summary="s",
        proposal=ProposedAction(
            action=ActionName.revert_config,
            params={"key": "prompt.chat", "version": 7},
            expected_effect="e",
            risk="low",
            undo=undo,
        ),
    )


def test_verify_recovered_goes_to_postmortem() -> None:
    assert verify_route(st(), "recovered", B) == {"verified": "recovered", "route": "postmortem"}


def test_verify_worse_proposes_undo_when_allowed() -> None:
    undo = {"action": "revert_config", "params": {"key": "prompt.chat", "version": 8}}
    out = verify_route(st(decision=_decision(undo), proposals_made=1), "worse", B)
    assert out["route"] == "propose" and out["decision"].proposal.params == {
        "key": "prompt.chat",
        "version": 8,
    }
    assert verify_route(st(decision=_decision(undo), proposals_made=2), "worse", B)["route"] == "postmortem"
    assert verify_route(st(decision=_decision(None), proposals_made=1), "worse", B)["route"] == "postmortem"


def test_verify_not_recovered_allows_one_more_cycle() -> None:
    out = verify_route(st(round=2, validated=["a"]), "not_recovered", B)
    assert out == {
        "verified": "not_recovered",
        "route": "plan",
        "verify_cycles": 1,
        "round": 2,
        "validated": [],
    }
    assert verify_route(st(verify_cycles=1), "not_recovered", B)["route"] == "postmortem"


def test_merge_keeps_old_and_drops_unknown_evidence_ids() -> None:
    ev = {"ev1": Evidence(id="ev1", source="logs", tool="t", query="q", finding="f")}
    new = h("a", "supported", 0.8).model_copy(update={"evidence_ids": ["ev1", "ev_made_up"]})
    merged = merge_hypotheses([h("a"), h("b")], [new], ev)
    assert [x.id for x in merged] == ["a", "b"]
    assert merged[0].evidence_ids == ["ev1"]


def test_open_theory_about_an_unrecorded_change_is_capped() -> None:
    ev = {
        "m1": Evidence(id="m1", source="metrics", tool="t", query="q", finding="prompt_version v1"),
        "c1": Evidence(id="c1", source="config", tool="t", query="q", finding="prompt.chat changed"),
    }

    def merged(ids: list[str], status: str = "open") -> float:
        new = h("a", status, 0.75).model_copy(update={"category": "prompt", "evidence_ids": ids})
        return merge_hypotheses([], [new], ev)[0].confidence

    assert merged(["m1"]) == 0.5
    assert merged(["m1", "c1"]) == 0.75
    assert merged(["m1"], "supported") == 0.75  # the validator judges supported answers


def test_host_settings_are_never_proposed_for_revert() -> None:
    def revert(key: str) -> ProposedAction:
        return ProposedAction(
            action=ActionName.revert_config, params={"key": key}, expected_effect="x", risk="low"
        )

    assert targets_host_setting(revert("env:LLM_MODEL_STRONG"))
    assert not targets_host_setting(revert("prompt.chat"))
