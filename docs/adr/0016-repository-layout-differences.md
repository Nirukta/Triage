# ADR 0016: Where the repository layout differs from the spec's tree

- Status: accepted
- Date: 2026-12-06

## Context

Spec section 5 lists file names for each package. A few modules ended up organised differently
while building. Each difference keeps the behaviour the spec describes; this record says where to
find it.

## Decision

| Spec name | Where it is | Why |
| --- | --- | --- |
| `app/triage/agents/orchestrator.py`, `telemetry.py`, `changes.py`, `single.py` | Nodes in `graph.py` (`plan`, `assess`, `conclude`, `single`, …); the specialist loop in `runner.py`; prompts in `app/triage/prompts/` | The nodes share one dependency object and the routing functions; splitting them across modules would scatter one state machine. The single-agent mode is a branch of the same graph, as the spec's baseline describes. |
| `app/triage/detector/export.py` | `app/triage/detector/history.py` | The minute loop already writes every scored minute to `signal_history` (ADR 0008), so the nightly job only fills gaps; one module owns that table. |
| `infra/scripts/backup.sh`, `restore.sh` | `infra/scripts/backup.py` (`backup` / `restore`) | Development is on Windows without a POSIX shell for scripts; Python runs everywhere. `make backup` and `make restore FILE=...` are unchanged. |
| `chaos/manifest.py`, `chaos/manifests/<run_id>.yaml` | `chaos/manifests.py`, `chaos/manifests/<run_id>.json` | JSON is read and written with the Pydantic model without an extra parser, and the evaluation reads the same files. The fields match the spec's manifest schema. |
| One `Dockerfile` per deployable folder | One `Dockerfile` at the root | There is one deployable (ADR 0007). `chaos/` and `eval/` run on a laptop or in GitHub Actions. |
| `app/common/pricing.yaml` | Same file | Listed for completeness: the spec mentions `pricing.yaml` without a path. |

## Consequences

- Readers following the spec's tree can map every file through this table.
- No behaviour or contract differs; tests and docs refer to the actual paths.
