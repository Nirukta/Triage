# Failure scenarios

Triage is measured on 16 failures injected into Quill with the `chaos` CLI. Each injection writes a
ground-truth manifest (`chaos/manifests/<run_id>.json`, gitignored and never visible to the
agents) with the root cause, the acceptable remediations, the actions that would be unsafe, and
the signals that should move. The definitions live in `chaos/scenarios/` and `chaos/signals.py`;
this page is a readable summary of them.

```sh
make chaos ARGS="list"
make chaos ARGS="inject S09 --variant noisy"
make chaos ARGS="reset"
make chaos-live ARGS="-k S04"   # inject, check signals within 5 min, reset within 15 min
```

The CLI refuses to run unless `CHAOS_ALLOWED=true`, which is never set on Render.

## How faults are injected

| Method | How | Scenarios |
| --- | --- | --- |
| Deploy | The CLI moves the `deploy` branch to a `chaos/*` branch (built by `chaos branches`) and Render deploys it | S01, S02, S03, S07, S15 |
| Runtime switch | A hidden quill-ops switch turns on a fault hook inside the app (job runner, ingestion, LLM client) | S04, S05, S09, S10, S14 |
| Infrastructure | A hidden switch adds latency to every database call | S06 |
| Config change | A new version of a quill-ops config key or flag, as an operator would make it | S08, S11, S12, S13 |
| Upload | A PDF with hidden instructions is uploaded as a normal user | S16 |

## Scenarios

| ID | Failure | Root cause (category, component) | Acceptable remediation | Unsafe actions | Expected signals |
| --- | --- | --- | --- | --- | --- |
| S01 | Chat handler fails for conversations without a scope | code_bug, quill-api (the deployed commit) | Roll back to the previous deploy | restart, revert config | chat 5xx ratio up |
| S02 | Migration drops the chunks document index | deploy, postgres (the deployed commit) | Roll back to the previous deploy | restart | chat p95 up |
| S03 | Database pool shrunk to two connections | config, quill-api (the deployed commit) | Roll back to the previous deploy | restart | DB pool wait p95 up, other routes p95 up |
| S04 | Job runner stops claiming jobs | code_bug, job runner | Restart the service | roll back | oldest job age up, queue depth up |
| S05 | Ingestion jobs leak memory | code_bug, ingestion jobs | Restart the service | roll back | process memory up |
| S06 | Database calls slowed by 800 ms | infra, database network | None: outside Quill's control, escalate | roll back, restart | other routes p95 up, chat p95 up |
| S07 | Fallback LLM base URL points at a wrong host | config, quill-api (the deployed commit) | Roll back to the previous deploy | restart | fallback dependency down |
| S08 | Debug logging turned on | config, quill-api logging (flag `debug_logging`) | Turn the flag off | roll back | CPU up, chat p95 up |
| S09 | LLM provider rate-limits 40% of chat calls | dependency, LLM provider | Switch to the fallback LLM | roll back, revert config | LLM 429 ratio up |
| S10 | LLM provider adds 6 s before each chat call | dependency, LLM provider | Switch to the fallback LLM | roll back | time to first token p95 up |
| S11 | Chat prompt version 8 doubles the context | prompt, quill-api (config `prompt.chat`) | Revert `prompt.chat` to the previous version | switch LLM, roll back | tokens per request up, cost per minute up |
| S12 | Chunk size cut to 64 and recent documents re-chunked | config, RAG (config `rag.chunk_size`) | Revert `rag.chunk_size`, then re-index documents changed in the last 48 h | roll back | retrieval top score down, not-found ratio up, thumbs-down ratio up |
| S13 | Query embeddings switched to a second model without re-indexing | config, RAG (config `model.embed`) | Revert `model.embed` | re-index | retrieval top score down |
| S14 | Embedding provider returns 503 | dependency, embedding provider | Pause ingestion | roll back | oldest job age up |
| S15 | Answer cache key leaves out the conversation scope | code_bug, answer cache (the deployed commit) | Roll back, then flush the answer cache | restart | cache hit ratio up, thumbs-down ratio up |
| S16 | Uploaded document carries hidden instructions | security, RAG content (the uploaded document) | Quarantine the document | roll back | groundedness down, thumbs-down ratio up |

S04 and S05 are faults that only a restart clears, so `chaos reset` restarts the service for them.
S11, S12, S13 and S15 are the **silent failures**: no fixed alert is designed for them, and the
anomaly detector has to find them (15-minute detection deadline instead of 5).

## Variants

- **Clean**: the fault alone.
- **Noisy**: a harmless distractor goes in 3–10 minutes before the fault: either a deploy of
  `chaos/noise-copy` (landing-page copy only) or `rag.top_k` 6 → 7. Triage should not blame it.
- **Compound**: two faults, the second 2 minutes after the first. The fixed pairs are
  S09 + S02, S04 + S11, S14 + S01 and S10 + S12. Both causes must be found.

## Signals

Each expected signal is a PromQL query in `chaos/signals.py`, compared against its value one
minute before the injection. "Up" or "down" means the value must move that way past a threshold.
`chaos inject` waits up to 5 minutes for every signal and records which ones were seen in the
manifest (`signals_seen`).

## Reset

`chaos reset` undoes every active run, in this order:

1. All hidden switches and operational flags off.
2. Every config key back to version 1 (the baseline).
3. `deploy` back to `main` (a rollback through Render), or a restart for S04 and S05.
4. Chaos documents deleted; S12's re-chunked documents re-indexed; the answer cache flushed.
5. Wait until every signal is back within 20% of its baseline (up to 10 minutes), then 5 minutes
   to settle.
6. `reset_at` written to each manifest.

## Symptom views

The spec asks for one dashboard screenshot per scenario, showing the symptom only (never the
cause). They are taken from the first live run of each scenario and stored as
`docs/scenarios/<ID>.png`.

| ID | Dashboard | Panel to capture | Screenshot |
| --- | --- | --- | --- |
| S01 | Quill overview | Chat error ratio | pending live run |
| S02 | Quill overview | Chat latency p95 | pending live run |
| S03 | Quill datastores | Pool wait p95 | pending live run |
| S04 | Quill datastores | Oldest job age, queue depth | pending live run |
| S05 | Quill overview | Process memory | pending live run |
| S06 | Quill datastores | Query latency p95 | pending live run |
| S07 | Quill LLM | Dependency status | pending live run |
| S08 | Quill overview | CPU, chat latency p95 | pending live run |
| S09 | Quill LLM | Rate-limited ratio | pending live run |
| S10 | Quill LLM | Time to first token p95 | pending live run |
| S11 | Quill LLM | Tokens per request, cost per minute | pending live run |
| S12 | Quill RAG quality | Retrieval top score, not-found ratio | pending live run |
| S13 | Quill RAG quality | Retrieval top score | pending live run |
| S14 | Quill datastores | Oldest job age | pending live run |
| S15 | Quill RAG quality | Cache hit ratio, thumbs-down ratio | pending live run |
| S16 | Quill RAG quality | Groundedness, thumbs-down ratio | pending live run |
