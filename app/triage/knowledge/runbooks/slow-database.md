# Database calls are slow or time out

Component: Postgres, connection pool. Symptom family: latency, errors.

## Symptoms
- Every route gets slower at the same time, including ones that do not call the LLM.
- Database spans in traces are long; `db_pool_wait_p95` rises or pool timeouts appear in logs.
- `QuillLatencySLO` and later `QuillHighErrorRate` (timeouts) fire.

## Likely causes
- Network latency between the service and the database (a platform or region issue).
- A pool that is too small for the load, often from a settings change in a deploy.
- A missing index after a migration: specific queries become sequential scans.

## Checks
1. Is the delay on every query (network) or on specific queries (plan or index)? Compare span durations by statement.
2. `db_pool_in_use` near its maximum with long waits means pool exhaustion; check deploy diffs for pool settings.
3. `list_migrations` for dropped indexes or changed columns near the onset.

## Safe actions
- A deploy changed pool settings or dropped an index: roll back that deploy (rolling back runs the migration downgrade).
- Network latency to the database: no in-app action helps; recommend an infrastructure fix and do not propose a restart or rollback.

## Avoid
- Restarting to "clear connections" without evidence of leaked connections.
