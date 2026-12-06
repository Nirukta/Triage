# Process memory keeps growing

Component: the service process, ingestion jobs. Symptom family: resources.

## Symptoms
- `process_memory_mb` climbs steadily and does not fall back after work finishes; `MemoryHigh` fires.
- The growth follows work volume (for example each ingestion job adds a step).
- Eventually the platform kills the process; `ServiceRestarts` may fire.

## Likely causes
- A leak in code that runs per job or per request: objects kept in a module-level list, cache or closure.
- An unbounded in-memory cache.

## Checks
1. Correlate memory growth with job and request counts.
2. `get_service_events`: memory-high records and restarts.
3. Recent deploys and diffs touching ingestion or caching code.

## Safe actions
- Restart the service (`restart_service`) to release memory; verify memory drops and stays flat for 10 minutes.
- If a deploy introduced the leak, roll it back.

## Avoid
- Treating it as a traffic spike when request rate is flat.
