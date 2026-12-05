# Embedding calls fail and ingestion stops

Component: embedding provider, ingestion jobs. Symptom family: dependency errors, backlog.

## Symptoms
- `embed_requests_by_outcome` shows errors (503 or timeouts).
- Documents stay in `embedding` status or move to `failed`; queue depth and the oldest job age rise; `QuillIngestionStalled` may fire.
- Chat may keep working (cached query embeddings) or fail on retrieval.

## Likely causes
- The embedding provider is down or throttling.
- The embedding model setting points at a model that is unavailable.

## Checks
1. `get_llm_stats` for the embedding feature: error outcomes and latency.
2. Ingestion job logs: the failing step and the error template.
3. Config history for `model.embed`.

## Safe actions
- Pause ingestion (`pause_ingestion` paused=true) so jobs stop failing and retrying; resume once embeddings work.
- If a config change caused it, revert the key.

## Avoid
- Restarting: the provider stays down. Reindexing while embeddings fail only adds failed jobs.
