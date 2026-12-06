# The service restarts repeatedly

Component: the service process. Symptom family: availability.

## Symptoms
- `ServiceRestarts` fires (two or more starts within 15 minutes).
- Short bursts of failed requests around each start; boot records in `get_service_events`.

## Likely causes
- The process runs out of memory and is killed (see the memory-growth runbook).
- A crash during startup after a deploy (bad settings, failing migration).
- Deliberate restarts by an operator or by an action.

## Checks
1. `get_service_events`: the reasons recorded with each stop and start, and the deploy SHA of each boot.
2. `process_memory_mb` before each restart.
3. Startup error logs right after each boot.

## Safe actions
- Memory-driven restarts: find and roll back the leaking change, or restart once to buy time.
- A deploy crashes on startup: roll back that deploy.

## Avoid
- Restarting again when the restarts are themselves the problem.
