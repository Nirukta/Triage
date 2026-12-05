# Users get cached answers that do not fit their question or scope

Component: answer cache. Symptom family: quality, security.

## Symptoms
- Cache hit ratio rises while thumbs-down rises; answers cite documents outside the user's chosen scope.
- No errors; latency may even improve.

## Likely causes
- The cache key misses a part of the request (scope, user or prompt version) after a code change.
- Cached answers outlive a document change (quarantine, reindex).

## Checks
1. `cache_hit_ratio` and `thumbs_down_ratio` together over time.
2. Deploy diffs touching the cache key.
3. Compare cited document IDs with the conversation scope in traces or logs.

## Safe actions
- If a deploy changed the cache key: roll back the deploy, then flush the answer cache (`flush_cache` namespace=answers).
- After quarantining or reindexing documents, flush the cache.

## Avoid
- Disabling retrieval or changing models.
