# ADR 0001: Record architecture decisions

- Status: accepted
- Date: 2026-11-18

## Context

The build specification is the source of truth, but it leaves some choices open. A reviewer of
this repository needs to see which choices were made, why, and where the implementation departs
from the spec.

## Decision

Every non-trivial choice the spec leaves open, and every deviation from it, gets a short ADR in
`docs/adr/NNNN-title.md` with three sections: context, decision, consequences. ADRs are numbered
in order and never renumbered. A superseded ADR stays in place with `Status: superseded by NNNN`.

## Consequences

- Decisions are reviewable in pull requests alongside the code that implements them.
- `docs/HANDOVER.md` (written at the end) can list deviations by linking to ADRs.
- Small cost: a few minutes per decision.
