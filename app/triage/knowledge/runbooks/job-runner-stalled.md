# Background jobs stop being processed

Component: job runner. Symptom family: backlog.

## Symptoms
- `QuillIngestionStalled` fires: the oldest queued job is older than 10 minutes.
- Queue depth grows steadily; uploaded documents stay `queued`.
- No error logs from ingestion: jobs are simply not picked up. The process is otherwise healthy (chat works).

## Likely causes
- The job runner is stuck: a lock is held and no jobs are claimed, or the runner task died without the process exiting.
- Ingestion is paused on purpose (check the `ingestion_paused` flag first).

## Checks
1. `list_flag_changes`: is `ingestion_paused` on?
2. `oldest_job_age_s` and `queue_depth` over time: a straight line up means nothing is claimed.
3. Runner logs: is `runner_heartbeat` still logged, and are jobs finishing (`job_failed` or ingestion progress events)?
4. Recent deploys: did the runner code change?

## Safe actions
- Restart the service (`restart_service`): the runner starts fresh and releases its lock.
- If a deploy changed the runner and the stall returns after a restart, roll back that deploy.

## Avoid
- Reindexing or flushing caches; they enqueue more work into a stuck queue.
