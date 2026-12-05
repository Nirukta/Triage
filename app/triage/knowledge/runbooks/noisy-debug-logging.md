# Log volume jumps and requests slow down slightly

Component: logging. Symptom family: cost, latency.

## Symptoms
- Log lines per minute rise many times over; most new lines are debug events.
- Small latency increase on routes that log per item; Loki ingestion cost rises.

## Likely causes
- The `debug_logging` flag was switched on and left on.
- A deploy raised the log level.

## Checks
1. `list_flag_changes` for `debug_logging`.
2. `query_logs` grouped by template: which event dominates.
3. Deploy diffs for log level changes.

## Safe actions
- Switch the flag off (`toggle_flag` name=debug_logging enabled=false) and check log volume returns to normal.

## Avoid
- Restarting: the flag is stored in the database and stays on.
