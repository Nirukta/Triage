# Handover

What was built, where it differs from the plan, what is still open, and how to run it day to day.

## What was built

- **Quill** (`app/quill`, `web/quill`): upload (PDF, DOCX, Markdown, text) with validation,
  ingestion jobs (parse, chunk, embed), hybrid retrieval with RRF, streamed chat with citations
  and a "not found" answer, summaries, an answer cache, feedback, a usage page, rate limits and
  demo limits. A 50-document demo corpus is in `data/corpus/`, and loadgen traffic with answer
  keys runs in-process.
- **Quill ops** (`app/quill_ops`): versioned config, operational flags, hidden chaos switches, and
  deploy and restart events, behind separate read, write and chaos tokens.
- **Observability**: OpenTelemetry straight to Grafana Cloud, the metric catalogue, GenAI spans,
  structured logs, 5 dashboards and 8 alert rules as code (`infra/grafana`).
- **Triage backend** (`app/triage`): alert intake with dedupe and grouping, a Grafana alert
  poller, an Isolation Forest plus robust-baseline anomaly detector that retrains nightly, the
  Postgres job queue (2 concurrent investigations), SSE step streams with resume.
- **Two read-only MCP servers** (`app/mcp`): telemetry and changes, with summarisers, redaction,
  caps and evidence storage.
- **Agents** (`app/triage/agents`): the LangGraph orchestrator with telemetry and change
  specialists, the grounding validator, budgets, Postgres checkpoints, a single-agent mode,
  verification and postmortems. Knowledge (runbooks, the architecture note and reviewed
  incidents) feeds the `recall` step.
- **Executor** (`app/triage/executor`): allowlisted actions, seven policies, approvals by hash
  and expiry, idempotency, the audit log and the Render API client. Dry run by default.
- **Slack**: incident threads and approve/reject cards in Socket Mode.
- **Frontends** (`web/`): the Triage command center (overview, incidents, live investigation
  view, replays, postmortem editor, knowledge, evaluation dashboard, chaos and settings) and the
  Quill app, sharing `packages/ui` and the generated `packages/api-client`.
- **Chaos** (`chaos/`): 16 scenarios in clean, noisy and compound variants, manifests, a reset
  procedure and live inject/reset tests (`make chaos-live`).
- **Evaluation** (`eval/`): live and replay harness, cassettes, scoring with an LLM judge and
  kappa, bootstrap intervals, Markdown and PNG reports, ablation comparisons, the quota plan, the
  detector evaluation and notebook, the red team (R1–R7), the Quill RAG evaluation and the PR gate.
- **Delivery**: one `Dockerfile` (non-root, digest-pinned), a Render Blueprint, CI (lint, types,
  tests, import contracts, integration tests against Postgres, secrets scan, dependency and image
  scans, idle-memory check), `promote.yml`, `eval-pr.yml`, `eval-live.yml`, Dependabot.

## Deviations from the specification

Every deviation is recorded with its reason in an ADR:

- [ADR 0005](adr/0005-final-spec-reconciliation.md): leftovers in the specification (token
  names, the Grafana URL, no reranker on the account at first).
- [ADR 0008](adr/0008-schema-additions-and-runtime-choices.md): schema additions and runtime
  choices (JSON-object mode for structured outputs, per-alias request options, Socket Mode,
  `MemoryHigh` as the seventh alert, detector training windows, and more).
- [ADR 0009](adr/0009-evaluation-security-and-delivery-choices.md): red-team injection paths,
  RAG results stored as eval runs, the replay seed format, Postgres in CI instead of
  Testcontainers, redaction at write time, dark-mode chart colours, image hardening.
- [ADR 0016](adr/0016-repository-layout-differences.md): where files sit differently from the
  spec's tree (agent nodes in one `graph.py`, `history.py`, `backup.py`, JSON manifests).

Smaller choices made at the end:

- Responses are gzip-compressed (SSE streams excepted). Without it the Triage bundle (642 KB)
  failed Lighthouse performance on a cold load; compressed it is 206 KB and every audited page
  scores at least 98 on performance and 100 on accessibility.
- Lighthouse runs from `e2e/lighthouse.ts` (Playwright signs in through the test hook, Lighthouse
  audits the same browser) with desktop settings, not through Lighthouse CI.
- pandas is not used: the detector notebook and reports need only the standard library,
  NumPy and matplotlib (matplotlib is an `eval` dependency, not in the image).

## Known limitations and open items

The app is deployed on Render and investigates live alerts. These still need time or a person:

- **Not yet run live:** the 16 scenarios' inject/reset checks (`make chaos-live`), the 48-case live
  benchmark (16 scenarios × 3 variants, one run each), ablations, the Quill RAG evaluation, R5–R7,
  and the detector evaluation (needs 7 clean days of traffic first).
  `docs/evaluation.md` and the README results table say "pending" until then.
- **Human steps:** approve the demo corpus; review the runbooks for leakage; fill in real prices
  in `app/common/pricing.yaml`; label 60 eval outcomes for kappa; mark 6–8 incidents as replay
  seeds (`python -m app.replays export INC-…`); take the scenario screenshots
  (`docs/scenarios.md`); record the 3-minute video and the GIF; rotate secrets, scan git history
  with gitleaks and make the repo public.
- **Browser tests:** the replay playback test needs a replay seed, and the approval test needs
  `E2E_APPROVAL_INCIDENT` and `E2E_APPROVER_LOGIN` (a live incident awaiting approval in a test
  environment). The other four pass locally.
- **What Triage cannot see on the host:** a settings save is recorded when the app next starts, so a
  deploy that crashes before startup leaves no record, and replacing one secret with another shows
  only as a restart (secret values are never stored).
- **Local runs share the Grafana stack with the live site.** Alerts and agent queries do not filter by
  environment, so a failure injected on a laptop can open an incident on the live site. Unset
  `OTEL_EXPORTER_OTLP_ENDPOINT` locally before breaking anything.
- **Replay evaluation** cannot measure detection or recovery, and allows every policy (it never
  executes anything).
- **Free tiers:** 512 MB and 0.1 CPU on Render, daily LLM request budgets, Grafana Cloud series
  and log limits.
- `pg_dump`/`pg_restore` must be installed for `make backup` / `make restore`.
- The append-only audit-log integration test leaves one row per run (it cannot delete it, which
  is the point).

## How to operate

### Deploy

Merge to `main`. CI runs; on success `promote.yml` fast-forwards the `deploy` branch and Render
builds and deploys it. Migrations run at startup under an advisory lock. Check `/api/health`:
`deploy_sha` should be the new commit.

### Roll back

- From Triage: approve a `rollback_deploy` proposal; the executor calls the Render API.
- By hand: in the Render dashboard, redeploy the previous successful deploy. Then fix forward on
  `main`; the next green build moves `deploy` again.
- A migration that must be undone: `make migrate` runs upgrades only; use
  `uv run python -m app.common.migrate downgrade <revision>` against the database (every
  migration has a downgrade), then redeploy the matching commit.

### Run the benchmarks

1. `make eval-quota ARGS="--cases 48"`: check the plan fits the daily LLM budgets.
2. Set `EVAL_RECORD=true` on Render (cassettes for replay).
3. Run `eval-live.yml` from GitHub Actions (suite `benchmark`, batches of 24; resume a run with
   its id). The same workflow with suite `chaos` runs the live inject/reset tests.
4. Replays and ablations: `make eval-replay ARGS="..."`, then
   `make eval-compare ARGS="--runs <base>,<a>,<b> --name ablations"`.
5. `make eval-rag`, `make eval-detector`, `make eval-redteam-release ARGS="--target https://..."`.
6. Copy the numbers into `docs/evaluation.md` and the README with the run ids they came from.

### Rotate secrets

| Where | Secrets | How |
| --- | --- | --- |
| Render dashboard | Provider keys, database URL, Grafana tokens, OAuth secrets, GitHub and Render tokens, Slack tokens, `TRIAGE_ADMIN_GITHUB_LOGIN` | Issue a new value at the provider, update it in Render, let the service restart, revoke the old one |
| Render (generated) | `SESSION_SECRET_*`, `ALERT_INTAKE_TOKEN`, `QUILL_OPS_*_TOKEN`, `QUILL_ADMIN_TOKEN` | Generate a new value in Render. New session secrets sign everyone out; a new `ALERT_INTAKE_TOKEN` must also go into the Grafana contact point |
| GitHub Actions secrets | The values `eval-pr.yml` and `eval-live.yml` use | Update after rotating the matching Render value |
| Local `.env` | Development copies | Update by hand; never commit it |

`QUILL_OPS_CHAOS_TOKEN` exists only on the laptop and in GitHub; Render holds only its SHA-256.

## Running costs observed

Every service runs on a free tier, so the bill so far is **$0**. Notional LLM cost (paid list
prices from `app/common/pricing.yaml`) per incident and per day is reported by the dashboards and
the evaluation once the live benchmark has run; record it here with the date.
