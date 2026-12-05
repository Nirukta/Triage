# LLM calls fail with connection or server errors

Component: LLM provider, configuration. Symptom family: dependency errors.

## Symptoms
- Chat requests fail with 5xx; logs show `APIConnectionError`, DNS failures or 5xx from the provider.
- `llm_requests_by_outcome` shows `error` instead of `ok`; the fallback model, if used, fails too.

## Likely causes
- A wrong base URL, model ID or API key in settings, often from a deploy that changed defaults.
- A provider outage.

## Checks
1. Look at the error message in logs: connection or name-resolution errors point at a wrong host; 401/403 at the key; 404 at the model ID.
2. Compare the onset with deploys and config changes; read the diff for settings defaults.
3. Check whether every model fails (shared cause such as the network or the key) or only one.

## Safe actions
- A deploy changed the host or model: roll back that deploy.
- Provider outage with a healthy fallback: switch to the fallback model.

## Avoid
- Flushing caches or reindexing: they do not touch the provider connection.
