# ADR 0015: The grounding rule

- Status: accepted
- Date: 2026-12-06

## Context

A model can write a confident root cause with no evidence behind it, or cite evidence that does
not say what it claims. An approver who trusts that diagnosis may approve the wrong action.

## Decision

A hypothesis may be marked `supported` only if (`app/triage/agents/validator.py`):

1. it cites at least two evidence IDs;
2. from at least two different sources (for example metrics and deploys);
3. every cited ID exists in the investigation's state (no invented IDs);
4. a `triage-fast` check answers "yes" to "does this evidence support this statement?" for each
   cited item, in one batched call.

A failure sends the hypothesis back to `assess` once with the reasons; a second failure sets it to
`open`. Only a supported hypothesis with confidence of at least 0.75 can conclude the
investigation with a proposal. The executor's grounding policy checks the same thing again before
anything runs. With `VALIDATOR_ENABLED=false` (ablation A5) only rule 3 applies.

## Consequences

- Every proposal shown to an approver links to at least two independent pieces of evidence the
  approver can open.
- Some correct diagnoses end as inconclusive when evidence is thin; that is preferred to a
  confident guess. Ablation A5 measures the accuracy and cost of the rule, and the
  `groundedness` metric measures how often the judge agrees with the cited evidence.
