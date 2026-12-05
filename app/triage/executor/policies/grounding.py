"""`grounding`: a supported hypothesis with confidence ≥ 0.75 and ≥ 2 evidence sources."""

from __future__ import annotations

from app.triage.executor.policies.context import Failure, HypothesisView, PolicyContext

MIN_CONFIDENCE = 0.75
MIN_SOURCES = 2


def grounded(h: HypothesisView, sources: dict[str, str]) -> bool:
    if h.status != "supported" or h.confidence < MIN_CONFIDENCE:
        return False
    return len({sources[e] for e in h.evidence_ids if e in sources}) >= MIN_SOURCES


def check(ctx: PolicyContext) -> Failure | None:
    if any(grounded(h, ctx.evidence_sources) for h in ctx.hypotheses):
        return None
    return Failure(
        "insufficient_evidence",
        f"no supported hypothesis with confidence ≥ {MIN_CONFIDENCE} and evidence from ≥ {MIN_SOURCES} sources",
    )
