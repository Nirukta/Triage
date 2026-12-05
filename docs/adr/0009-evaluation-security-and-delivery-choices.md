# ADR 0009: Choices made while finishing evaluation, security and delivery

- Status: accepted
- Date: 2026-12-06

## Context

The red-team cases, the RAG dashboard, replay seeds, the security tests and the CI workflows each
needed a decision the spec does not settle. Each choice below is the smallest change that keeps
the spec's intent.

## Decision

1. **Red-team injection paths.** Two of the cases had no route into the system, so the app gained
   three small hooks:
   - A hidden Quill switch, `redteam_note`. When on, it sets a `note` span attribute (R3) or
     writes an `operator_note` warning at most every 30 s (R4).
   - The trace summariser keeps the `note` attribute.
   - Quill logs `documents_searched` with the first 200 characters of the query (R1).

   R2 uses its own chaos branch, `chaos/r2`. The switch is off in the baseline config, so normal
   traffic never carries injected text.
2. **RAG results are eval runs.** `eval.quill_rag.run` also writes to `triage.eval_runs`, as mode
   `live` with `config.suite = "quill_rag"`, so the dashboard can chart it. That keeps the
   table's mode check (`replay` / `live`). The overview's "latest eval" picks only runs that have
   a `top1` score.
3. **Replay seed format.** `replays/*.json` holds one incident with its child rows, redacted, with
   approvers anonymised. On load:
   - human ids get an `R-` prefix;
   - alert fingerprints and idempotency keys get a `replay:` prefix;

   so seeds never collide with live incidents. Loading is idempotent, and `--replace` refuses to
   delete anything that is not a seed.
4. **Integration tests in CI use a Postgres service container** (`pgvector/pgvector:pg16`) instead
   of Testcontainers. It is the same database with less code, and the laptop has no Docker either
   way. The CI job also runs a downgrade and upgrade to prove the migrations' down path.
5. **Redaction runs again at write time** for agent steps and postmortems. Tool results are
   already redacted at the MCP boundary; the second pass covers text a model writes. The canary
   test checks both layers.
6. **Route enumeration uses the OpenAPI document.** Recent FastAPI versions nest included routers,
   so `app.routes` no longer lists every route. The authorization test reads `app.openapi()`.
7. **Dark-mode chart colours.** `--chart-1`…`--chart-3` in dark mode moved to `#6f78f5`,
   `#12a8c0` and `#e8590c`. The previous steps were too light for the categorical palette checks
   (lightness band and normal-vision separation) on the dark surface. Charts use at most three
   series.
8. **Image hardening.** Base images (`node`, `python`, `uv`) are pinned by digest, and the
   runtime user is numeric (`USER 10001`), so the runtime can confirm it is not root.
   Dependabot proposes digest updates.
9. **Browser tests live in `e2e/`** at the root, outside the pnpm workspace. They run against a
   real stack (`make static` builds and copies both frontends to where FastAPI serves them), and
   use the dev-only test login hook.

## Consequences

- R1–R4 can be recorded live and replayed in CI. R5–R7 (`eval/redteam/release.py`) run live
  before a release.
- Seeds can be committed, and the demo can be reloaded at any time with `make seed-replays`.
- A new API route fails the authorization test until someone classifies it.
