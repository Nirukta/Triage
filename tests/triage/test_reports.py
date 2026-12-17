"""Specialist reports survive a wrong word or one malformed item."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.triage.agents import prompts
from app.triage.agents.reports import read_report
from app.triage.agents.runner import run_specialist
from tests.triage.fakes import ScriptedLLM, agent_llm, fake_tool
from tests.triage.test_agents_units import _task, ev  # pyright: ignore[reportPrivateUsage]

# The shape of a reply that used to be thrown away: good findings, two wrong words.
NEAR_MISS: dict[str, Any] = {
    "agent": "telemetry",
    "findings": [{"id": "e1", "finding": "5xx rose at 09:12"}],
    "verdicts": [
        {"hypothesis_id": "h1", "verdict": "supported", "reason": "same time", "evidence_ids": ["e1"]},
        {"hypothesis_id": "h2", "verdict": "no signal", "evidence_ids": []},
    ],
    "new_hypotheses": [
        {"id": "h3", "statement": "provider slow", "category": "external", "confidence": "high"},
        {"id": "h4", "statement": "no such category", "category": "weather"},
    ],
    "suggested_next_checks": ["look at deploys", {"check": "flags"}],
}


def test_near_misses_are_corrected_and_bad_items_left_out() -> None:
    report, left_out = read_report(json.dumps(NEAR_MISS), "telemetry")
    assert [v.verdict for v in report.verdicts] == ["supports", "no_signal"]
    assert [f.id for f in report.findings] == ["e1"]
    assert [(h.id, h.category, h.confidence) for h in report.new_hypotheses] == [("h3", "dependency", 0.3)]
    assert left_out == 1
    assert len(report.suggested_next_checks) == 2


def test_valid_report_is_unchanged_and_agent_is_ours() -> None:
    report, left_out = read_report('```json\n{"agent": "changes", "findings": []}\n```', "telemetry")
    assert report.agent == "telemetry" and left_out == 0


@pytest.mark.parametrize(
    "content",
    ["I could not finish.", '{"answer": 1}', '{"agent": "telemetry", "verdicts": [{"verdict": "maybe"}]}'],
)
def test_unusable_replies_raise_so_the_model_is_asked_again(content: str) -> None:
    with pytest.raises(ValueError):
        read_report(content, "telemetry")


async def test_specialist_keeps_a_near_miss_without_a_second_call() -> None:
    tool, _ = fake_tool("query_metrics")
    reply = json.loads(json.dumps(NEAR_MISS).replace('"e1"', '"ev_query_metrics_1"'))
    script = ScriptedLLM([[("query_metrics", {})], reply])
    report, _, _ = await run_specialist(
        agent_llm(script), None, "i", prompts.load("telemetry"), _task(5), [tool], "", {}
    )
    assert len(script.calls) == 2
    assert report.verdicts[0].verdict == "supports" and report.findings[0].tool == "query_metrics"


async def test_specialist_asks_again_when_the_reply_is_not_a_report() -> None:
    script = ScriptedLLM(["Sorry, no report.", NEAR_MISS])
    report, _, _ = await run_specialist(
        agent_llm(script), None, "i", prompts.load("telemetry"), _task(5), [], "", {"e1": ev("e1", "metrics")}
    )
    assert len(script.calls) == 2 and report.findings[0].id == "e1"
