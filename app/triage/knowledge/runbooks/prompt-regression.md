# Cost, tokens or latency jump after a prompt change

Component: prompt configuration. Symptom family: cost, latency, quality.

## Symptoms
- `QuillLLMCostSpike` fires; input tokens per request step up.
- Latency rises with the token count; answer style or quality changes.

## Likely causes
- A new prompt version adds long instructions or repeats retrieved context.
- A larger `rag.top_k` adds more context per request.

## Checks
1. `list_config_changes` for `prompt.*` and `rag.top_k`; `get_prompt_diff` for the changed prompt.
2. `llm_tokens_per_request` before and after the change time.
3. `get_llm_stats`: average input tokens by feature.

## Safe actions
- Revert the prompt key to the previous version (`revert_config`) and check that tokens per request return to the baseline.

## Avoid
- Switching to the fallback model: the prompt stays just as long.
