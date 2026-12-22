# ADR 0008: Schema additions and runtime choices made while building

- Status: accepted
- Date: 2026-12-05

## Context

Building the specification on the real platform (one free Render service, the Supabase session
pooler, Grafana Cloud over OTLP, hosted NVIDIA models) showed gaps and conflicts the spec does not
settle. Each choice below is the smallest change that keeps the spec's intent.

## Decision

### Database

1. **Extra columns and tables** (baseline migration `0001`):
   - `quill.ops_events.kind` also allows `service`: boot, graceful-shutdown and memory-high
     records, which `get_service_events` reads (the spec asks for them but the kind list lacks it).
   - `triage.alerts.stale` marks alerts first seen more than 15 minutes after they started.
   - `triage.agent_steps.step_type` also allows `error` (structured-output failures, spec section 9).
   - `triage.settings` (kill switch, demo settings), `triage.log_templates` (Drain3 state per
     service, so "new template" is meaningful) and `triage.slack_threads` (one thread per incident).
2. **Uploads are kept** after parsing: the document's file endpoint and re-indexing need the bytes.
3. **Row-level security against Supabase's `postgres` user.** That user bypasses RLS, so the
   app runs `SET ROLE app_runtime` (NOLOGIN, NOBYPASSRLS) on every connection. `audit_log` has
   INSERT and SELECT only for that role.

### Runtime

4. **One connection holds every background task's advisory lock**, because the free pooler allows
   few connections. LangGraph's checkpointer uses its own pool of at most 2 psycopg connections
   with prepared statements disabled (poolers do not support them).
5. **Checkpoint deserialisation is allowlisted** to the graph's own models (LangGraph otherwise
   accepts any importable type from checkpoint rows).
6. **MCP servers are built per incident** and reached through FastMCP's in-memory client. The
   incident ID the spec carries in an `X-Incident-Id` header is bound when the server is built, and
   no HTTP port or bearer token is needed inside one process. Tools are loaded with
   `langchain-mcp-adapters`, and the tool names are checked against a fixed allowlist (SEC-03).
7. **The executor reaches the graph only as `ExecutorPort`** (`app/triage/contracts.py`); agents,
   MCP servers and Slack never import `app.triage.executor`.
8. **Chaos API endpoints proxy to `CHAOS_RUNNER_URL`**: `chaos serve` runs on a laptop, never on
   Render, and holds the chaos and write credentials.
9. **The seventh alert rule is `MemoryHigh`** (process memory) instead of `QuillDiskHigh`: there is
   no node exporter and no persistent disk on a free Render service; memory is what scenario S05
   moves. An eighth rule, `QuillLLMErrors`, was added later: a failed chat answer is an SSE `error`
   event on a 200 response, so the HTTP error-rate rule misses a provider outage.
10. **Logs reach Loki through the OpenTelemetry bridge** with `service`, `event` and `level` as log
    attributes. One process hosts every logical service, so `service` comes from the logging
    module (`app.quill.*` → `quill-api`, `app.triage.*` → `triage`, ...), and LogQL filters on it.
11. **SQLAlchemy auto-instrumentation is skipped on SQLAlchemy 2.1**: the instrumentor supports
    only `< 2.1` and does nothing there. asyncpg spans cover every query.
12. **Windows development uses a selector event loop** (`python -m app.serve`, and a pytest hook),
    because psycopg's async mode cannot run on the Proactor loop. Render runs Linux and is not
    affected.

### Models

13. **Structured outputs use JSON-object mode.** The hosted reasoning models loop on whitespace
    in strict JSON-schema mode, so each role puts the Pydantic schema in its system prompt,
    requests `{"type": "json_object"}`, validates with Pydantic, and retries once with the
    validation error. This keeps the behaviour of spec section 9 ("Structured outputs").
14. **Per-alias request options** (`LLM_REQUEST_OPTIONS`, a JSON object). These turn a model's
    thinking on or off, or set its reasoning effort, per role. On the free tier a reasoning model
    can spend minutes and thousands of tokens on one call; with thinking off, a fast-model planner
    call drops from about 70 s to about 4 s with valid output. The options are configuration, not
    code, so evaluation runs can compare settings.

### Executor

15. **Dry-run executions do not count** towards `cooldown` and `daily_limit`: they change nothing,
    and counting them would block real actions after a dry-run rehearsal.
16. **`rollback_deploy` relevance** needs a `deploy`/`code_bug` hypothesis whose `change_ref` names
    a deploy made *after* the rollback target. Rolling back to the suspect deploy itself would keep
    the bad change, so "that SHA or a later one" is read as "the suspect is later than the target".
17. **Executor refusals are results, not exceptions.** A missing approval, a hash mismatch, a lost
    approver role or a failing policy at run time returns a `failed` `ActionResult` with
    `details.refused` set, marks the proposal `failed` and writes `action.refused` to the audit
    log; the graph then verifies nothing and writes the postmortem.

### Knowledge and Slack

18. **Triage embeds with its own alias, `triage-embed`** (same model as `quill-embed`). Quill's
    fault switches and per-alias metrics then never affect, or get polluted by, Triage's
    knowledge searches.
19. **Memory items are written when a postmortem is reviewed**, not when the graph ends, as the
    review endpoint in section 7 says; unreviewed conclusions never reach future investigations.
20. **The hosted embedding endpoint screens content** and refuses some passages with 422 (it
    refused a runbook about instructions hidden in documents). The indexer embeds a refused batch
    one item at a time and skips refusals with a warning. Quill's ingestion must expect the same
    for uploaded documents.
21. **Slack runs in Socket Mode** (no public endpoint). `/api/slack/events` serves the same
    handlers over HTTP only when `SLACK_SIGNING_SECRET` is set, and Bolt rejects unsigned or stale
    requests with 401 (SEC-08). Model output is sent as plain text, never mrkdwn.

### Detector

22. **Training excludes incident windows instead of manifest windows.** Manifests never reach the
    app (spec section 11), so the in-app retrain drops `[opened_at - 5 min, resolved_at + 10 min]`
    of every incident, plus minutes without traffic. The offline evaluation (`eval/detector.py`)
    still uses the manifests.
23. **The minute loop writes every scored minute to `signal_history`**, so the 6-hour baseline is
    always current; the nightly export only fills gaps. Anomalies go to the alert intake
    in-process, and `get_anomaly_context` reads the anomaly alert's stored payload, so no detector
    HTTP endpoints are needed inside the single process.
24. **The model is stored pickled in `triage.detector_models`.** Only the app role writes that
    table; loading checks the object type.

### Observability

25. **Each process has its own `service.instance.id`**, so it exports its own metric series. With
    one shared series, a restarted process sends `app_starts_total = 1` again, which looks like no
    change, and `increase()` never sees the restart. `ServiceRestarts` counts series first seen in
    the last 15 minutes instead (`APP_STARTS_15M` in `app/common/metrics.py`).
26. **The alert poller takes only alerts labelled `triage="true"`.** `push.py` sets the label on
    every rule; a Grafana Cloud stack also fires its own stock alerts (for example `asserts_up`),
    which are not incidents of this app.
27. **`QuillLLMCostSpike` uses a PromQL subquery** (`quantile_over_time(0.5, …[24h:5m])`) instead
    of a recording rule: Grafana-managed rules evaluate it directly, and a zero median yields no
    data instead of a division by zero.
28. **Slow queries are a log event, not a metric.** The catalogue has no slow-query metric, so
    queries over 500 ms log `slow_query` (SQL verb and table only, never parameters), and the Data
    stores dashboard counts them in Loki.
29. **Jobs for a deleted incident complete without retrying**, and a failed job's error names the
    innermost exceptions of an exception group instead of "unhandled errors in a TaskGroup".
30. **Each start records why it happened.** Agents cannot read the Render API, so the app stores a
    snapshot of its host settings at every boot and compares it with the previous one
    (`app/quill_ops/boot.py`). A changed setting becomes a config record with an `env:` key. Only
    listed settings are read, and credentials are stored as "set", never as values.

### Investigation

31. **A spent token budget still allows one evidence check.** The spec jumps straight to `conclude`.
    One round of both specialists can use more than 150,000 tokens, so a supported answer was never
    validated and every such incident ended as inconclusive.
32. **Specialist reports are repaired, not rejected.** Known near misses ("supported" for
    "supports") are corrected and an invalid item is left out; the model is asked again only when the
    reply holds nothing usable (`app/triage/agents/reports.py`).
33. **Shared code logs under the app it works for.** One process hosts both apps, so the LLM and
    database modules cannot tell who called them. Each request and job sets its service
    (`service_scope`), which labels its log lines and adds a `service` attribute to its spans.
    `query_logs` treats `level` as a minimum severity and shows warnings when there are no errors.
34. **An open theory that blames an unrecorded change is capped at 0.5.** A deploy, config or prompt
    cause with no evidence from the changes tools must not outrank one that has evidence.

## Consequences

- The schema matches section 6 plus the listed additions; tests cover RLS, the role grants and the
  append-only audit log.
- Replay and ablation results depend on `LLM_REQUEST_OPTIONS` as well as the model IDs, so the
  evaluation report records both.
