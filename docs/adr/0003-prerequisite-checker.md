# ADR 0003: Prerequisite checker scope

- Status: accepted (amended 2026-12-01 for the final spec: Render + Supabase)
- Date: 2026-11-18

## Context

The spec asks for `infra/scripts/check_prereqs.py` that "prints OK for all 7 checks": LLM (chat per
alias, one embedding per embedding alias, one rerank), Grafana (`up` and the Alertmanager alerts
API), GitHub, Slack, Supabase (`select 1` and the `vector` extension) and Render (get service).

## Decision

- The seven checks are `nvidia`, `groq` (the LLM check split per provider, since each has its own
  key and limits), `grafana`, `github`, `slack`, `supabase`, `render`.
- `nvidia` also checks that both embedding models return 1,024-dimension vectors. The rerank call
  runs only when `LLM_MODEL_RERANK` is set, because no NVIDIA reranking model was available to
  the account at setup time (ADR 0005); it is needed only for the knowledge layer.
- `grafana` also sends an empty OTLP/HTTP trace export with the write token, so the app's
  telemetry path is verified before observability is built. The checker reads `GRAFANA_OTLP_ENDPOINT`,
  `GRAFANA_OTLP_INSTANCE_ID` and `GRAFANA_WRITE_TOKEN` (checker-only names, as the human copies
  them from Grafana). The app reads the spec's `OTEL_EXPORTER_OTLP_ENDPOINT` and
  `OTEL_EXPORTER_OTLP_HEADERS` (`Authorization=Basic base64(<instance-id>:<write-token>)`),
  which are built from the same values when Render is set up.
- `github` reads the repo with both `GITHUB_READ_TOKEN` and `GITHUB_DEPLOY_TOKEN`.
- `supabase` checks both projects: `DATABASE_URL` (dev, used locally) and `DATABASE_URL_PROD`
  (a checker-only name; on Render the prod string is set as `DATABASE_URL`).
- `render` gets the service when `RENDER_SERVICE_ID` is set. The service only exists after the
  Blueprint is created during deployment setup, so before that the check verifies the API key alone.
- The script uses the standard library for HTTP and imports `asyncpg` lazily for the Supabase
  check, so it runs through `make check-prereqs` (`uv run`). It refuses non-https URLs and scrubs
  known secret values from any printed error.

## Consequences

- `make check-prereqs` (alias `make prereqs`) runs the checker against the gitignored `prereqs.env`.
- The checker can pass 7/7 before Render is set up; afterwards the human adds `RENDER_SERVICE_ID` and the render check
  becomes the full "get service" check.
