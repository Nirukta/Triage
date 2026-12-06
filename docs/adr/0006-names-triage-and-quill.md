# ADR 0006: Names: Triage and Quill

- Status: accepted
- Date: 2026-12-02

## Context

The human renamed the project: the incident investigator Sentinel becomes **Triage** and the
document Q&A app Lumen becomes **Quill**. The rename is the only change; everything else follows
the build specification, whose text and file name now use the new names too
(`Triage — Build Specification for a Coding Agent final.md`).

## Decision

- Every own name is renamed, keeping its case: `Sentinel`/`SENTINEL`/`sentinel` become
  `Triage`/`TRIAGE`/`triage`, and `Lumen`/`LUMEN`/`lumen` become `Quill`/`QUILL`/`quill`. This
  covers packages, modules (`app/quill`, `app/quill_ops`, `app/triage`), env vars (`TRIAGE_*`,
  `QUILL_*`), LLM aliases (`triage-strong`, `triage-fast`, `quill-chat`, `quill-embed`),
  Postgres schemas (`triage`, `quill`), job queues, routes (`/quill`, `/quill/api`,
  `/quill/ops`), metric, span and cookie names (`triage_session`, `quill_session`), the Render
  service (`triage`) and the GitHub repo (`triage`).
- Third-party names stay unchanged: `GRAFANA_*`, `RENDER_*`, `GITHUB_*`, `SLACK_*`, `NVIDIA_*`,
  `GROQ_*`, `DATABASE_URL`, `OTEL_*`. So do scenario IDs (S01 to S16), build-step and section
  numbers, the red-team canary and `chaos/*` branch names.
- The Vite packages are `quill-web` and `triage-web`; the shared ones are `@triage/ui` and
  `@triage/api-client`.

## Consequences

- Local `prereqs.env` keys were renamed in place (`LLM_MODEL_QUILL_CHAT`, `QUILL_GITHUB_*`,
  `TRIAGE_GITHUB_*`, `TRIAGE_ADMIN_GITHUB_LOGIN`).
- The GitHub OAuth apps are named "Quill" and "Triage", with callbacks
  `/quill/api/auth/callback` and `/api/auth/callback`.
- The git history before 2026-12-02 uses the old names.
