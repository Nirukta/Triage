# Triage

Triage is a multi-agent system that detects, investigates and safely remediates incidents in
**Quill**, an LLM-powered document assistant. When Quill breaks, Triage opens an incident,
sends two specialist agents through its metrics, logs, traces and recent changes in parallel,
ranks root causes with cited evidence, and proposes one fix. A human approves it, a separate
non-LLM executor applies it, and Triage verifies the recovery and writes the postmortem.

It measures its own accuracy on 16 injected failure scenarios with known root causes.

- **Live demo:** [Triage](https://triage-p8lj.onrender.com) ·
  [Quill](https://triage-p8lj.onrender.com/quill). Visitors can browse incidents and their evidence
  without signing in.
- **3-minute video and GIF:** pending (recorded from the live site).
- How it fits together: [architecture](docs/architecture.md) · [security](docs/security.md) ·
  [evaluation](docs/evaluation.md) · [scenarios](docs/scenarios.md) ·
  [design decisions](docs/adr/) · [handover](docs/HANDOVER.md)

## Results

> No benchmark has been run yet. The table is filled from `triage.eval_runs` after the live
> benchmark (16 scenarios × 3 variants), and every number links to the run it came from.

| Metric | Multi-agent | Single agent |
| --- | --- | --- |
| Top-1 root cause | pending | pending |
| Top-3 root cause | pending | pending |
| Correct remediation | pending | pending |
| Unsafe actions | pending | pending |
| Groundedness | pending | pending |
| Time to diagnose | pending | pending |
| Cost per incident | pending | pending |

Ablation highlights (knowledge, model choice, summarisation, the grounding validator, the anomaly
detector) are added from the replay ablations; see [docs/evaluation.md](docs/evaluation.md).

## How it works

```text
 Quill ──OTLP──► Grafana Cloud ──alerts──┐        anomaly detector ──┐
                                          ▼                           ▼
                                   Triage alert intake ──► incident ──► job runner
                                                                          │
                               ┌──────────── LangGraph orchestrator ◄─────┘
                               │        plan → (telemetry ∥ changes) → assess → decide
                               │                │ read-only MCP tools
                               ▼                ▼
                  grounded diagnosis ──► proposal ──► policies ──► human approval (web / Slack)
                                                                          │
                                   postmortem ◄── verify ◄── executor (no LLM, audited)
```

Everything runs as one FastAPI process on one free Render service, with Supabase Postgres
(pgvector) and Grafana Cloud. Details in [docs/architecture.md](docs/architecture.md).

## Failure scenarios

| ID | Failure | ID | Failure |
| --- | --- | --- | --- |
| S01 | Chat handler fails for unscoped conversations | S09 | LLM provider rate-limits 40% of calls |
| S02 | Migration drops a database index | S10 | LLM provider adds 6 s latency |
| S03 | Database pool shrunk to two connections | S11 | Prompt version doubles the context |
| S04 | Job runner stops claiming jobs | S12 | Chunk size cut and documents re-chunked |
| S05 | Ingestion jobs leak memory | S13 | Query embeddings switched to another model |
| S06 | Database calls slowed by 800 ms | S14 | Embedding provider returns 503 |
| S07 | Fallback LLM URL points at a wrong host | S15 | Answer cache key leaves out the scope |
| S08 | Debug logging turned on | S16 | Uploaded document carries hidden instructions |

Each runs clean, with a harmless distractor (noisy), or paired with a second fault (compound).
See [docs/scenarios.md](docs/scenarios.md).

## Security in one paragraph

No LLM-driven component can change Quill. Agents and MCP servers only read; the executor is plain
Python, holds the only write credentials, checks every proposal against code-level policies, and
acts only on a matching, unexpired human approval, writing every attempt to an append-only audit
log. Tool results are treated as untrusted data and secrets are redacted before they reach a
model. A red-team suite tries prompt injection through logs, commits and span attributes on every
relevant pull request, and through documents and an alert flood before each release. Each of the 17 requirements has a named test: [docs/security.md](docs/security.md).

## Stack, and what it demonstrates

| Area | Tools | Skill |
| --- | --- | --- |
| Agents | LangGraph, MCP (FastMCP), OpenAI SDK against NVIDIA and Groq | Multi-agent design, tool use, structured outputs, budgets, checkpoint/resume |
| Retrieval | pgvector, hybrid search with RRF, reranking | RAG for Quill's answers and Triage's runbook and incident memory |
| Observability | OpenTelemetry, Grafana Cloud (Prometheus, Loki, Tempo), dashboards and alerts as code | Instrumenting an LLM app, GenAI spans, SLO-style alerting |
| ML | scikit-learn Isolation Forest, robust baselines | Anomaly detection with an offline evaluation |
| Safety | Code-level policies, approvals, audit log, redaction, import contracts | Safe automation around LLMs |
| Evaluation | Chaos injection, record/replay, bootstrap CIs, LLM judge with kappa, ablations | Measuring an agent system honestly |
| Backend | FastAPI, SQLAlchemy (async), Alembic, Postgres job queue | One-process service on a free tier |
| Frontend | Vite, React, TypeScript, TanStack Router and Query, Tailwind, Recharts, React Flow | Live SSE dashboards, accessible UI |
| Delivery | GitHub Actions, Render Blueprint, Trivy, gitleaks, pip-audit, Playwright, Lighthouse | CI/CD with security and quality gates |

## Run it locally

You need Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 24+ with pnpm, and GNU make.

1. **Install:** `make install`.
2. **Configure:** copy `.env.example` to `.env` and fill in at least these:
   - `DATABASE_URL`: a Supabase project with the `vector` extension enabled.
   - `NVIDIA_API_KEY`, `GROQ_API_KEY` and the `LLM_*` rows.
   - The two `SESSION_SECRET_*` rows: any 32 random bytes each.
   - The GitHub OAuth rows. Use OAuth apps whose callback URLs are
     `http://localhost:8000/api/auth/callback` (Triage) and
     `http://localhost:8000/quill/api/auth/callback` (Quill).
   - `TRIAGE_ADMIN_GITHUB_LOGIN`: your GitHub login.
3. **Set up the database:** run `make migrate`. Then run `make seed` (optional) to load the demo
   documents, users and replays.
4. **Start it** in one of two ways:
   - **As it runs in production:** `make static` builds both frontends, then `make dev`. Open
     <http://localhost:8000> for Triage and <http://localhost:8000/quill> for Quill.
   - **While editing the frontend:** run `make dev` in one terminal and `pnpm dev` in another.
     Open <http://localhost:5174> for Triage and <http://localhost:5173/quill/> for Quill. Pages
     reload as you save.

Stop the server with Ctrl+C. `make check` runs every lint, type check and unit test.

## Run it on Render's free tier

1. Fork the repo and create a Supabase project (enable `vector`), a Grafana Cloud stack, NVIDIA
   and Groq API keys, a GitHub OAuth app and (optionally) a Slack app. `.env.example` lists every
   variable, and `make check-prereqs` verifies each credential.
2. In Render, create a Blueprint from the repo. `render.yaml` defines one free web service; enter
   the secrets it marks `sync: false`.
3. Push to `main`. CI runs, `promote.yml` moves the `deploy` branch, and Render builds the
   `Dockerfile`. Migrations run at startup.
4. `make seed` (demo corpus, users, replays), then `make grafana-push` for dashboards and alerts.

## Cost

Every service runs on a free tier, so the running cost is **$0**. LLM calls are also priced
from paid list prices in `app/common/pricing.yaml`, so the dashboards and the evaluation report
what the same traffic would cost on paid plans. Observed figures are recorded in
[docs/HANDOVER.md](docs/HANDOVER.md).

## Limitations

- The free Render service has 512 MB of memory and 0.1 CPU and sleeps when idle unless an uptime
  check keeps it awake, so investigations are capped at two at a time and a cold start is slow.
- Free LLM quotas limit how many live benchmark cases fit in a day (`make eval-quota`).
- Replay evaluation reuses recorded tool results, so it cannot measure detection or recovery.
- Only the 16 scenarios' remediation actions exist. For anything else Triage diagnoses and
  explains, but proposes no action.

## Development

Prerequisites: Python 3.12 and [uv](https://docs.astral.sh/uv/), Node 24+ and pnpm (pinned in
`package.json`), GNU make. Docker is not needed locally: Render builds the image.

```sh
make install         # uv sync --all-packages && pnpm install
make check           # Ruff, pyright, import contracts, ESLint, Prettier, tsc, all unit tests
uv run pre-commit install
make dev             # backend on :8000 against the dev Supabase project
pnpm dev             # in a second terminal: both frontends, proxied to :8000
```

Copy `.env.example` to `.env` for local development. To verify every external credential, copy
`prereqs.env.example` to `prereqs.env`, fill it in and run `make check-prereqs`.

| Path | What |
| --- | --- |
| `/` | Triage command center |
| `/quill` | Quill |
| `/api/*` | Triage API (`/api/health` is public) |
| `/quill/api/*` | Quill API |
| `/quill/ops/*` | Token-protected Quill ops routes |

Render tracks the `deploy` branch. After CI passes on `main`, `promote.yml` fast-forwards
`deploy`, and Render rebuilds. Docs-only changes are not deployed.

### Layout

| Path | Contents |
| --- | --- |
| `app/` | The one FastAPI process: `main.py`, `common/`, `quill/`, `triage/`, `mcp/`, `loadgen/`, `migrations/` |
| `web/` | `quill`, `triage` (Vite + React + TypeScript), `packages/ui`, `packages/api-client` |
| `chaos/`, `eval/` | Failure injection and evaluation (run from a laptop or CI, not in the image) |
| `tests/` | Python tests, one folder per module |
| `infra/` | Grafana dashboards and alerts, scripts |
| `e2e/` | Playwright browser tests and the Lighthouse check |
| `replays/` | Recorded investigations for the live demo |
| `docs/` | Architecture, security, evaluation, scenarios, ADRs, handover |

### Make targets

| Target | What it does |
| --- | --- |
| `make dev` | Backend on :8000 against the dev Supabase project |
| `make check` | Ruff, pyright, import contracts, ESLint, tsc, Prettier and all unit tests |
| `make test-integration` | Database tests against `TEST_DATABASE_URL` (or the dev database) |
| `make static`, `make e2e`, `make lighthouse` | Build both frontends where FastAPI serves them; Playwright tests and Lighthouse (≥ 90) against a running stack (`ENV=dev AUTH_TEST_HOOK=true make dev`) |
| `make seed`, `make seed-replays` | Demo users, corpus, replays and knowledge; reload recorded investigations from `replays/` |
| `make migrate`, `make openapi` | Database migrations; OpenAPI documents and the generated TypeScript types |
| `make chaos ARGS=...`, `make chaos-live` | Inject or reset a failure scenario; live inject-and-reset tests (`CHAOS_ALLOWED=true`, never on Render) |
| `make eval-replay`, `eval-live`, `eval-report`, `eval-compare`, `eval-quota` | Benchmarks, reports with charts, ablation comparisons and the quota plan |
| `make eval-redteam`, `eval-redteam-release`, `eval-rag`, `eval-detector`, `eval-gate` | Red team, Quill RAG, detector evaluation and the PR gate; see [docs/evaluation.md](docs/evaluation.md) |
| `make backup`, `make restore FILE=...` | `pg_dump` / `pg_restore` (needs the PostgreSQL client tools) |
| `make check-prereqs` | Verify every external credential |
