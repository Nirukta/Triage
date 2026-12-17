# The service restarts repeatedly

Component: the service process. Symptom family: availability.

## Symptoms
- `ServiceRestarts` fires (two or more starts within 15 minutes).
- Short bursts of failed requests around each start; boot records in `get_service_events`.

## Likely causes
- The process runs out of memory and is killed (see the memory-growth runbook).
- A crash during startup after a deploy (bad settings, failing migration).
- Deliberate restarts by an operator or by an action: each merge and each settings save on the host
  restarts the service, so two of them within 15 minutes are enough to fire the alert.

## Checks
1. `get_service_events`: the reason recorded with each start (new version, changed settings, crash) and
   the deploy SHA of each boot.
2. `list_config_changes`: keys starting with `env:` are settings changed on the host.
3. `process_memory_mb` before each restart.
4. Startup error logs right after each boot.

## Safe actions
- Memory-driven restarts: find and roll back the leaking change, or restart once to buy time.
- A deploy crashes on startup: roll back that deploy.
- Only deploys and settings saves, and the service is healthy now: no action.

## Avoid
- Restarting again when the restarts are themselves the problem.
