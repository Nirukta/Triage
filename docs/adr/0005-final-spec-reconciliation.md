# ADR 0005: Reconciling leftovers in the final specification

- Status: accepted (replaces the 2026-11-22 laptop-only version of this ADR)
- Date: 2026-12-01

## Context

The final specification (2026-12-01) runs the whole system as one free Render web service
(Docker built by Render, 512 MB) with Postgres on Supabase; the laptop runs no Docker. A few
places still carry wording from earlier versions, or contradict each other.

## Decision

1. **GitHub token (b) is `GITHUB_DEPLOY_TOKEN` with Contents: read and write.** The checklist
   still says "`actions:write` for the executor", but the variable table, the deploy branch flow
   (section 16) and the chaos CLI use `GITHUB_DEPLOY_TOKEN` "(contents: write on the repo), used
   only to move the `deploy` branch". Nothing dispatches workflows any more.
2. **Layout follows the section 5 tree.** The section 16 module table and Dockerfile sketch use
   other paths (`app/quill/api`, `app/quill/ingest`, `app/quill/ops`, `app/detector`,
   `app/triage/slack`, `apps/`, `packages/`). The tree is binding ("create exactly this tree"),
   so modules are `app/quill` (with `rag/`), `app/quill_ops`, `app/triage/detector`,
   `app/triage/slack_bot`, and frontends are under `web/`.
3. **`$GRAFANA_URL` in the alert poller means `GRAFANA_API_URL`**, the only Grafana stack URL in
   section 3. No new variable is added.
4. **No reranking model yet.** None of NVIDIA's reranking endpoints answered for this account on
   2026-12-01 (404 / not found for account), and the model list contains no reranker.
   `LLM_MODEL_RERANK` stays empty until the knowledge layer. If no hosted reranker is available then, that work will
   propose an alternative (for example an LLM rerank with `triage-fast`) in its own ADR.
5. **"Windows Firewall left on"** in the Grafana checklist item is a leftover from the laptop
   version and needs no action.


## Consequences

- The human creates GitHub token (b) with Contents: read and write on the repo only.
- If the human prefers the spec text itself fixed, these points are the edits to make; the
  code follows this ADR until then.
