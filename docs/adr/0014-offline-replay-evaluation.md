# ADR 0014: Offline replay evaluation

- Status: accepted
- Date: 2026-12-06

## Context

A live benchmark case injects a fault, waits for detection, investigates, approves, verifies and
resets: about 8 minutes, and it breaks the shared service while it runs. Repeats, ablations and a
check on every pull request would take days of live runs and exhaust the free LLM quotas.
Telemetry also never repeats exactly, so two live runs of one configuration are not comparable.

## Decision

1. **Record once, replay many times.** With `EVAL_RECORD=true`, every MCP tool call made during a
   live case is stored, and the harness writes it as a cassette
   (`eval/cassettes/<scenario>/<variant>/<run_id>.jsonl`).
2. **Replay runs the real agent graph** against the cassette. Tool calls are matched by tool name
   and normalised arguments: times become offsets from the injection, rounded to 60 s, with a
   nearest-match fallback within ±300 s; a miss returns `no_data` and is counted. Only the LLM is
   live.
3. **Replay never executes actions.** It stops at the approval request; policies that need the
   live service's history allow everything.
4. **Live runs are kept for headline numbers** (the 48-case benchmark and A1 live). Replay is used
   for repeats, ablations A1–A5 and the pull-request gate (`eval-pr.yml`).
5. **Leave-one-scenario-out recall.** In replay, past incidents of the scenario being tested are
   hidden from the knowledge layer, so memory cannot leak the answer.

## Consequences

- Configuration changes are compared on identical evidence, so differences come from the agents.
- A PR that changes prompts or agents gets a scored before/after table in minutes.
- Replay cannot measure detection, recovery or anything that depends on new tool calls the
  recording does not contain; `replay_misses` reports how often that happens. New cassettes are
  needed when tools change.
