# ADR 0012: Grafana Cloud for metrics, logs and traces

- Status: accepted
- Date: 2026-12-06

## Context

Triage investigates through telemetry, so Quill needs real metrics, logs and traces with a query
API. Self-hosting Prometheus, Loki and Tempo needs a machine with several gigabytes of memory
running all the time; the deployment is one free Render service with 512 MB.

## Decision

1. **Telemetry goes straight to Grafana Cloud's free tier over OTLP/HTTP** from the app's
   OpenTelemetry SDK. There is no collector: the process exports metrics, logs and traces itself.
2. **Dashboards and alert rules are code** (`infra/grafana/`) pushed with `push.py`, so they are
   reviewed and versioned with the app.
3. **Triage reads Grafana through its HTTP APIs** (PromQL, LogQL, Tempo search, the alerting
   API) with a read-only token. The alert poller pulls firing alerts, so Grafana never needs to
   reach the service.
4. **LLM calls carry GenAI span attributes** (system, model, alias, feature, prompt version,
   token usage, cost) but never prompt or document text, so the LLM usage tool can group calls
   by model, feature and prompt version without storing user content.

## Consequences

- No observability infrastructure to run, and the same stack a real team would use.
- Free-tier limits (series, log volume, retention) cap the metric catalogue and the sampling.
  The catalogue in spec section 12 is sized for them, and usage is checked after the first day.
- Investigations depend on Grafana Cloud being reachable; a tool failure is returned to the agent
  as data (errors-as-data) instead of crashing the investigation.
