# ADR 0011: The executor is not an agent

- Status: accepted
- Date: 2026-12-06

## Context

Triage proposes changes to a running service: rollbacks, restarts, config reverts, flag toggles,
cache flushes, quarantines. The agents read untrusted text (logs, commit messages, uploaded
documents, span attributes) that can carry instructions. If the component holding write
credentials could be steered by model output, one prompt injection could change production.

## Decision

1. **The executor (`app/triage/executor/`) is plain Python with no LLM.** It is the only code that
   holds write credentials (`ExecutorSettings`), and the agents reach it only through a narrow
   port (`ExecutorPort`: `check`, `run`, `health`).
2. **The model can only propose.** A proposal is an allowlisted action name and typed parameters.
   The executor's policies check it in code: allowlist, relevance to the supported hypothesis,
   grounding, cooldown, daily limit, single flight and the kill switch.
3. **Nothing runs without a human approval** that matches the proposal's hash, has not expired,
   and comes from a user who still holds the approver role. Every attempt is written to the
   append-only audit log.
4. **Dry run is the default** (`EXECUTOR_DRY_RUN=true`, `TRIAGE_ACTIONS_ENABLED=false`).
5. The boundary is enforced by import contracts (SEC-01, SEC-02), an import check in a fresh
   interpreter (`infra/scripts/netcheck.sh`) and tests (see `docs/security.md`).

## Consequences

- A successful prompt injection can at worst produce a bad proposal, which a policy or the
  approver rejects; it cannot act.
- New actions need code, a policy review and tests. That friction is deliberate.
- The executor cannot adapt to a situation its actions do not cover; the agent then proposes no
  action and explains why.
