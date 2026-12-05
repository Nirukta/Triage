# Chat answers are slow

Component: quill-api, LLM provider. Symptom family: latency.

## Symptoms
- `QuillLatencySLO` fires for `/api/conversations/{id}/messages` (p95 above 3 s).
- Time to first token (`llm_ttft_p95`) is high; users see the "responding slowly" banner.
- Error rate stays normal.

## Likely causes
- The LLM provider answers slowly (provider-side queueing or a slow model).
- Prompts grew: more retrieved context, a longer system prompt, or more history. Input tokens per request rise with them.
- The database is slow, so retrieval takes longer before the LLM call starts.

## Checks
1. Split the latency: in a slow trace, compare the `llm.generate` span with the `rag.retrieve` and database spans.
2. Compare `llm_tokens_per_request` (input) before and after the onset. A step up points at a prompt or retrieval configuration change; check `list_config_changes`.
3. If the LLM span alone grew and tokens are flat, the provider is slow; check `get_llm_stats` latency by model.
4. If database spans grew, follow the slow-database runbook.

## Safe actions
- Provider slow and tokens flat: switch to the fallback model (`switch_llm_fallback` enabled).
- Tokens stepped up after a config change: revert that config key to its previous version (`revert_config`).

## Avoid
- Rolling back a deploy when no deploy happened near the onset.
