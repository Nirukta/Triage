# The LLM provider returns 429 (rate limited)

Component: LLM provider. Symptom family: dependency errors.

## Symptoms
- `QuillLLMThrottling` fires: more than 10% of `quill_llm_requests_total` end with outcome `429`.
- Log events `llm_rate_limited` appear; some chat requests fail or retry for a long time.

## Likely causes
- Provider-side quota or rate limits, shared with other users of the same key.
- A traffic spike, or a retry storm after earlier errors.

## Checks
1. `get_llm_stats` for the window: errors by model and feature. Throttling limited to the chat model while embeddings are fine points at the chat provider.
2. Check request rate: if traffic did not rise, the limit moved on the provider side.
3. Check that no deploy or config change touched the model or retry settings.

## Safe actions
- Switch chat to the fallback provider (`switch_llm_fallback` enabled) and verify the 429 share drops.
- Switch back once the provider recovers.

## Avoid
- Restarting the service: limits are held by the provider, not the process.
