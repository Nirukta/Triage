# Triage

Triage is a multi-agent system that detects, investigates and safely remediates incidents in
**Quill**, an LLM-powered document assistant. It measures its own accuracy on 16 injected failure
scenarios with known root causes.

> Work in progress. Design decisions are recorded in [`docs/adr/`](docs/adr/).

Everything runs on free tiers:

- one Render web service, which runs the whole backend and serves both frontends
- Supabase Postgres with pgvector
- Grafana Cloud for telemetry
- NVIDIA and Groq for LLMs

You don't need Docker on your machine: Render builds the `Dockerfile` from GitHub.

| Path | What |
| --- | --- |
| `/` | Triage command center |
| `/quill` | Quill |
| `/api/*` | Triage API (`/api/health` is public) |
| `/quill/api/*` | Quill API |
| `/quill/ops/*` | token-protected Quill ops routes |

## Prerequisites

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node 24+ and pnpm (the version is pinned in `package.json` `packageManager`)
- GNU make

## Getting started

```sh
make install         # uv sync --all-packages && pnpm install
make check           # Ruff, pyright, ESLint, Prettier, tsc, all unit tests
uv run pre-commit install
make dev             # backend on :8000 (uvicorn --reload) against the dev Supabase project
pnpm dev             # in a second terminal: both frontends, proxied to :8000
```

To verify every external credential:

1. Copy `prereqs.env.example` to `prereqs.env` and fill it in.
2. Run `make check-prereqs`.

For local development, copy `.env.example` to `.env`.

## Deploys

Render tracks the `deploy` branch. After CI passes on `main`, `promote.yml` fast-forwards
`deploy`, and Render rebuilds. Docs-only changes are not deployed. Render settings and secrets
come from `render.yaml`, a Blueprint in which every secret is `sync: false`.

## Layout

| Path | Contents |
| --- | --- |
| `app/` | the one FastAPI process: `main.py`, `common/`, `quill/`, `triage/`, `mcp/`, `loadgen/`, `migrations/` |
| `web/` | `quill`, `triage` (Vite + React + TypeScript), `packages/ui`, `packages/api-client` |
| `chaos/`, `eval/` | failure injection and evaluation (run from a laptop or CI, not in the image) |
| `tests/` | Python tests, one folder per module |
| `infra/` | Grafana dashboards and alerts, scripts |
| `docs/` | architecture, security, evaluation, ADRs |

## Make targets

`make dev`, `check`, `test-integration`, `e2e`, `seed`, `seed-replays`, `migrate`, `openapi`,
`chaos ARGS=...`, `eval-replay`, `eval-live`, `backup`, `restore FILE=...`, `check-prereqs`.
Targets for features that are not built yet exit with a message saying so.
