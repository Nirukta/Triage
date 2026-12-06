# Architecture

Two products share one deployment:

- **Quill**: an LLM document assistant. Users upload files and ask questions; answers cite the
  passages they come from.
- **Triage**: watches Quill, opens incidents, investigates them with LLM agents, proposes a fix,
  and after a human approves, applies it, verifies recovery and writes the postmortem.

Everything runs on free tiers: one Render web service, Supabase Postgres with pgvector, Grafana
Cloud for metrics, logs and traces, and NVIDIA/Groq for models. The decisions behind this are in
[`adr/`](adr/).

```text
             browser                                  Slack
   /  (Triage)        /quill (Quill)                    │
        │                  │                            │
┌───────▼──────────────────▼────────────────────────────▼──────────────┐
│ FastAPI (app/main.py, one process)                                    │
│                                                                       │
│  Quill API ──► RAG chat, ingestion ─────────────► OTLP ──► Grafana    │
│      ▲            (jobs queue)                                Cloud   │
│      │ faults (chaos switches, config)                         │      │
│  Quill ops API ◄── chaos CLI (laptop / CI)                     │      │
│                                                                ▼      │
│  Alert intake ◄── Grafana alert poller, anomaly detector ◄── PromQL   │
│      │                                                                │
│      ▼                                                                │
│  Job runner (2 slots) ──► agent graph (LangGraph)                     │
│                             │  MCP tools (read-only)                  │
│                             ├─► telemetry: Prometheus, Loki, Tempo    │
│                             ├─► changes: deploys, config, GitHub      │
│                             └─► knowledge: runbooks, past incidents   │
│                             ▼                                         │
│                     proposal ──► human approval (web / Slack)         │
│                                        ▼                              │
│                     executor (policies, audit) ──► Quill ops / Render │
└───────────────────────────────┬───────────────────────────────────────┘
                                ▼
                     Supabase Postgres (quill, triage, public schemas)
```

## Backend (`app/`)

| Package | Role |
| --- | --- |
| `main.py`, `wiring.py` | App factory and lifespan (migrations, background tasks); `wiring.py` is the composition root and the only place outside the executor that sees write credentials |
| `common/` | Settings, database (every connection runs as `app_runtime`, so row-level security applies), LLM router with budgets and pricing, sessions and CSRF, logging, OpenTelemetry, metrics, the Postgres job queue and runner, background task supervisor |
| `quill/` | Quill API: upload and parsing, chunking and embedding jobs, hybrid retrieval (vector + keyword, RRF fusion), streamed chat with citations, answer cache, rate limits, the URL output filter |
| `quill_ops/` | Quill's operational surface: versioned config, chaos switches, deploy and service events, all token-protected |
| `mcp/` | Two MCP servers bound to the agents, **telemetry** and **changes**: read-only tools that summarise, redact and store every result as evidence |
| `triage/api/` | Triage API, alert intake and grouping, the SSE step stream |
| `triage/detector/` | Isolation-forest anomaly detector over Quill's signals |
| `triage/agents/` | The investigation graph: `intake → recall → plan → (telemetry ∥ changes) → assess → decide → validate → propose → approval → execute → verify → postmortem`; a single-agent mode for ablation A1 |
| `triage/knowledge/` | Runbooks, reviewed postmortems and the architecture note, embedded for recall, with a reranker |
| `triage/executor/` | Policies (allowlist, cooldown, daily limit, grounding, kill switch, relevance, single flight), actions against Quill ops and the Render API, audit; dry-run by default |
| `triage/slack_bot/` | Incident threads and approve/reject buttons (signature-verified) |
| `replays.py` | Export and load recorded investigations for the demo (`make seed-replays`) |

The two backend safety rules are enforced by import contracts and tests, not only by convention:

1. Agents, MCP servers and the Slack bot cannot import the executor.
2. Only the executor's settings read write credentials.

[security.md](security.md) has the details.

## Data

- `quill` schema: users, documents, uploads, chunks (pgvector, HNSW), conversations, messages,
  feedback, config and ops events. Row-level security per user.
- `triage` schema: users and roles, incidents, alerts, hypotheses, evidence, agent steps,
  proposals, approvals, action executions, postmortems, memory items, eval runs and results,
  an append-only audit log, settings, and tool recordings for replay.
- `public`: the job queue, rate counters and LLM budgets. These are the free-tier replacements
  for Redis.

Migrations are Alembic (`app/migrations/`). They run at startup under an advisory lock, and every
migration has a downgrade.

## Frontend (`web/`)

A pnpm workspace with two Vite + React apps. FastAPI serves both on the same origin as their APIs.

- `web/triage` (`/`) has these pages:
  - overview;
  - incident list;
  - live incident view: agent graph, timeline, hypotheses, evidence renderers, approval bar;
  - replays;
  - postmortem editor;
  - knowledge;
  - evaluation dashboard;
  - chaos and settings (admin only).
- `web/quill` (`/quill`): library with live ingestion status, document viewer (PDF.js with
  passage highlighting), streamed chat with citation chips and feedback, usage.
- `web/packages/ui`: design tokens, primitives and composites.
- `web/packages/api-client`: types generated from the OpenAPI documents (`make openapi`), a fetch
  client with CSRF, and SSE hooks with reconnect and `Last-Event-ID`.

## Outside the image

- `chaos/`: scenario injection and reset, the git branches for code-change scenarios, and an
  optional runner (`chaos serve`) the admin page can drive. See [scenarios.md](scenarios.md).
- `eval/`: the evaluation harness, cassettes, scoring, judge, red team, RAG evaluation and the PR
  gate. See [evaluation.md](evaluation.md).
- `e2e/`: Playwright tests and the Lighthouse check against a running stack (`make static`, then
  `make e2e` and `make lighthouse`).
- `infra/`: Grafana dashboards and alert rules, prerequisite checker, backup and restore,
  `netcheck.sh`.
