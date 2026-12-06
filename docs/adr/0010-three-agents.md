# ADR 0010: Three agents: an orchestrator and two specialists

- Status: accepted
- Date: 2026-12-06

## Context

An investigation has to read two very different kinds of evidence: telemetry (metrics, logs,
traces, LLM usage, RAG quality, anomaly signals) and changes (deploys, commits, config versions,
flags, migrations, restarts). One agent holding every tool sees about 15 tool descriptions at
once, spends its budget switching between the two worlds, and tends to stop at the first
plausible story. The spec asks for a multi-agent system and a single-agent baseline to measure
whether the split is worth it.

## Decision

1. **Three LLM roles in one LangGraph graph** (`app/triage/agents/graph.py`):
   - the **orchestrator** (`triage-strong`) plans 2–4 hypotheses, assesses the specialists'
     reports, decides whether to run another round, and concludes with a ranked decision and at
     most one proposed action;
   - the **telemetry investigator** and the **change investigator** (`triage-fast`) each run a
     tool loop over only their own MCP server and return an `EvidenceReport`.
2. **The specialists run in parallel** (`Send` fan-out) on tasks the orchestrator writes, for up
   to three rounds. Each specialist has its own tool-call budget (12 and 10).
3. **Specialists cannot see each other's tools.** Each is bound to one MCP server, which keeps
   prompts short and makes a specialist's evidence attributable.
4. **A single-agent baseline** (`AGENT_MODE=single`: one ReAct loop with the union of both tool
   sets, 22 tool calls, `triage-strong`) shares the rest of the graph, so ablation A1 compares
   only the investigation strategy.

## Consequences

- Telemetry and change evidence are gathered at the same time, so wall-clock time is the slower
  specialist rather than the sum of both.
- The cheaper model does the tool-heavy work; the stronger model only reasons over summaries.
- Coordination costs extra orchestrator calls. Ablation A1 reports whether the split pays for
  them in accuracy, and A3 tries other strong/fast assignments per role.
