# ADR 0007: One free Render service

- Status: accepted
- Date: 2026-12-02

## Context

The final specification (section 16) runs the whole system as one free Render web service:
Docker, 512 MB RAM, 0.1 CPU, region `singapore`. Render builds the repo's `Dockerfile` from
GitHub, and the developer never runs Docker. Postgres + pgvector is on Supabase. The spec asks for
this ADR ("One free Render service"). Its scaffold (Dockerfile, `render.yaml`, `promote.yml`,
`app/main.py`, the CI image job) was written early; going live still needs the human
steps (Blueprint, secrets, UptimeRobot).

## Decision

1. **One process.** `app/main.py` is the only entry point. It mounts the APIs (`/api`,
   `/quill/api`, `/quill/ops`) before a catch-all that serves the built frontends: `/quill/*`
   from `static/quill`, and everything else from `static/triage`. Missing files fall back to the
   SPA's `index.html`. Unknown API paths get the JSON 404 error body, never HTML. When the
   frontends are not built (backend-only local runs), a small placeholder page is shown instead.
2. **Health.** `/api/health` is liveness. It needs no auth, always returns 200 while the process
   serves, and reports `status`, `deploy_sha`, `memory_mb` (VmRSS from `/proc`) and `db` (`ok`,
   `error` or `not_configured`). `/api/ready` returns 503 unless `select 1` succeeds, so a
   Supabase blip does not fail Render's health check or trigger restarts.
3. **Deploys.** Render tracks the `deploy` branch. `promote.yml` fast-forwards `deploy` to a
   main commit after CI passes on a push. It never force-pushes, skips docs-only changes, and
   creates `deploy` from the first green main commit.
4. **CI builds the same image.** The `image` job in `ci.yml` runs `docker build`, starts the
   container, and asserts that `/` and `/quill/` serve the frontends, that `deploy_sha` matches,
   and that idle memory is under 300 MB.
5. **Deviations from the spec's Dockerfile sketch:**
   - `node:24-slim` instead of `node:20-slim`: the repo declares `engines.node >= 24` and pins
     pnpm 12, which do not install on Node 20.
   - `tsconfig.base.json` is copied into the web stage, because every frontend tsconfig extends
     it.
   - The `pyproject.toml` files of `chaos/` and `eval/` (only those files) are copied, so
     `uv sync --frozen` can read the workspace. `--no-install-workspace` keeps their code and the
     root package out of the venv; Uvicorn imports `app` from the working directory.
     `.dockerignore` excludes the rest of `chaos/` and `eval/`.
   - Uvicorn runs via `exec`, so it receives SIGTERM directly, with `--forwarded-allow-ips='*'`
     so `--proxy-headers` trusts Render's proxy.
   - Base images are pinned by digest before v1.0, as the spec requires.
6. **Blueprint.** `render.yaml` declares every variable. Secrets are `sync: false`; internal
   random tokens and session secrets use `generateValue: true`; safety switches default to off
   (`TRIAGE_ACTIONS_ENABLED=false`, `EXECUTOR_DRY_RUN=true`). `QUILL_OPS_CHAOS_TOKEN` and
   `DATABASE_URL_PROD` are never set on Render.

## Consequences

- The Dockerfile is first built in CI and on Render, never on the laptop. A broken image shows
  up as a red `image` job before `deploy` moves.
- Values that `generateValue` creates (for example `ALERT_INTAKE_TOKEN`) are copied from the
  Render dashboard into the chaos CLI's environment and the `eval-live.yml` secrets.
- Alembic at startup, the job runner, background tasks and the Render API client follow with the deployment work.
