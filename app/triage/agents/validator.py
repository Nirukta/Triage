"""Grounding rule (spec section 9, `validator.py`).

A hypothesis may be `supported` only if: (a) it cites ≥ 2 evidence IDs, (b) from ≥ 2 different
`source` values, (c) all IDs exist in state, and (d) a `triage-fast` check answers "yes" to "does
this evidence support this statement?" for each cited item (one batched call). With
`VALIDATOR_ENABLED=false` only (c) is checked.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from app.triage.agents import prompts
from app.triage.agents.llm import AgentLLM
from app.triage.agents.outputs import ValidatorOutput
from app.triage.agents.state import Evidence, Hypothesis

MIN_IDS = 2
MIN_SOURCES = 2


@dataclass
class Verdict:
    ok: bool
    reasons: list[str] = field(default_factory=lambda: list[str]())


def structural_reasons(h: Hypothesis, evidence: Mapping[str, Evidence], *, full: bool = True) -> list[str]:
    """Rules (a) to (c); with `full=False` only (c)."""
    reasons: list[str] = []
    missing = [e for e in h.evidence_ids if e not in evidence]
    if missing:
        reasons.append(f"cites evidence IDs that do not exist: {', '.join(missing)}")
    if not full:
        return reasons
    cited = [e for e in dict.fromkeys(h.evidence_ids) if e in evidence]
    if len(cited) < MIN_IDS:
        reasons.append(f"cites {len(cited)} existing evidence item(s); at least {MIN_IDS} are required")
    sources = {evidence[e].source for e in cited}
    if len(sources) < MIN_SOURCES:
        reasons.append(
            f"evidence comes from {len(sources)} source(s) ({', '.join(sorted(sources)) or 'none'}); "
            f"at least {MIN_SOURCES} different sources are required"
        )
    return reasons


async def validate(
    h: Hypothesis,
    evidence: Mapping[str, Evidence],
    llm: AgentLLM | None,
    *,
    enabled: bool,
    incident_id: str,
) -> Verdict:
    reasons = structural_reasons(h, evidence, full=enabled)
    if reasons or not enabled:
        return Verdict(not reasons, reasons)
    if llm is None:
        return Verdict(False, ["no validator model available"])
    cited = list(dict.fromkeys(e for e in h.evidence_ids if e in evidence))
    items = "\n".join(
        f"- evidence_id={e} source={evidence[e].source} tool={evidence[e].tool}: {evidence[e].finding}"
        for e in cited
    )
    out = await llm.structured(
        prompts.load("validator"),
        f"Hypothesis: {h.statement}\n(category {h.category}, change_ref {h.change_ref})\n\nEvidence:\n{items}",
        ValidatorOutput,
        role="validator",
        incident_id=incident_id,
    )
    if out is None:
        return Verdict(False, ["the validator could not check the evidence"])
    answered = {i.evidence_id: i for i in out.items}
    for e in cited:
        item = answered.get(e)
        if item is None:
            reasons.append(f"{e}: not checked by the validator")
        elif not item.supports:
            reasons.append(f"{e} does not support the statement: {item.reason}")
    return Verdict(not reasons, reasons)
