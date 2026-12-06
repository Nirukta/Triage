# Architecture overview

One FastAPI process on one Render web service runs every logical service:
- **quill-api**: the chat product. Users upload documents (PDF, text), which are parsed, chunked and embedded into Postgres with pgvector; chat answers use hybrid retrieval (vector + full-text, fused with RRF) and an LLM, streamed over SSE, with citations. Answers are cached in `answer_cache` keyed by user, question, scope, prompt version, model and retrieval settings.
- **job runner**: a Postgres-backed queue processed by an asyncio task in the same process: ingestion (parse, chunk, embed) and reindex jobs. Uses advisory locks so only one runner claims jobs.
- **quill-ops**: runtime configuration (versioned config keys such as `prompt.chat`, `rag.top_k`, `rag.chunk_size`, `model.embed`, `llm.fallback_enabled`), operational flags (`debug_logging`, `ingestion_paused`), the answer cache flush, and the ops event log (config, flag, deploy, cache, ingestion and service events).
- **LLM providers**: NVIDIA-hosted chat and embedding models; a Groq-hosted fallback chat model behind `llm.fallback_enabled`.
- **Database**: Supabase Postgres through the session pooler, with a small connection pool; Alembic migrations run at startup under an advisory lock.
- **Telemetry**: metrics, logs and traces go to Grafana Cloud over OTLP. Deploys, config changes and flags are annotated on dashboards.
- **Triage**: the incident investigator (this system) runs in the same process, reads telemetry and change history through read-only tools, and changes Quill only through the executor after human approval.

Deploys come from the main branch through CI; each boot writes a service record with its SHA, so deploy history is in the ops event log. Rollback can reach the two most recent previous deploys.
