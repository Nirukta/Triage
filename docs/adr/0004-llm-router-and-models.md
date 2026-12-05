# ADR 0004: LLM router on the OpenAI SDK, NVIDIA chat and embeddings

- Status: accepted (rewritten 2026-12-01 for the final spec; earlier versions used LiteLLM and
  local sentence-transformers embeddings, see git history)
- Date: 2026-11-19

## Context

The final specification runs everything on a 512 MB Render instance, so there is no room for
LiteLLM or local models. `app/common/llm.py` becomes a small router on the OpenAI Python SDK
(NVIDIA and Groq are OpenAI-compatible); embeddings and reranking come from NVIDIA's API; daily
budgets live in Postgres (`llm_budget`); tracing uses GenAI span attributes instead of Langfuse.

## Decision

1. **Routing by alias.** `fallback-chat` goes to Groq at `FALLBACK_BASE_URL`; every other alias
   goes to `https://integrate.api.nvidia.com/v1`. Model IDs are plain provider model names (no
   `nvidia_nim/` or `groq/` prefixes). One `AsyncOpenAI` client per provider, created lazily.
2. **Retries are ours alone.** Clients are built with `max_retries=0`, so one attempt is one HTTP
   request. The router retries 3 times (1 s, 2 s, 4 s) on 429, 5xx and timeouts only, never on
   refused connections, DNS or TLS errors. Every attempt counts against the alias's daily budget.
3. **Embeddings** call `/v1/embeddings` with `dimensions=1024`, `encoding_format=float` and
   NVIDIA's `input_type` (`passage` for indexing, `query` for search) and `truncate=END`. Vectors
   are checked against `EMBEDDING_DIM = 1024` (the `vector(1024)` columns). Embedding calls are
   budgeted, retried and priced like chat calls, because NVIDIA's free limit counts them too.
4. **Budgets** use `PostgresBudgetStore` (an upsert on `llm_budget (alias, day)` returning the new
   count); tests use `InMemoryBudgetStore`.
5. **Tracing.** Each call runs in an `llm.generate` or `llm.embed` span with `gen_ai.*` attributes
   (system, operation, model, input/output tokens) plus alias, feature, prompt version, cost and
   attempts. No prompt or output text is ever put on spans or logs.
6. **Unit tests and the SDK transport.** OpenAI SDK 3.x sends requests through `httpx2`, which
   respx cannot intercept. The SDK still accepts a classic `httpx.AsyncClient` at runtime, so
   `LLMClient(http_client=...)` exists for tests only; production uses the SDK default. A socket
   guard fails any non-loopback connection in unit tests.
7. **Model choices (human, 2026-11-19; embeddings 2026-12-01).** Each was tested live:

   | Alias | Model ID | Note |
   | --- | --- | --- |
   | `triage-strong`, `judge` | `mistralai/mistral-large-4-1t-a52b` | spec recommendation |
   | `triage-fast` | `nvidia/nemotron-3.5-lightning-30b-a3b` | 0.8 s, correct tool call |
   | `quill-chat` | `nvidia/nemotron-3.5-bolt-e4b` | 0.5 s, correct tool call |
   | `fallback-chat` | `openai/gpt-oss-120b` (Groq) | **deviation**, see below |
   | `quill-embed` | `nvidia/nemotron-3.5-embed-1b` | native 2,048 dims, returns 1,024 on request |
   | `embed-alt` | `nvidia/nemotron-3.5-embed-8b` | native 4,096 dims, returns 1,024 on request |

   **Deviation:** the spec recommends "a Llama-class Groq model" for `fallback-chat`, but GroqCloud
   no longer serves any Llama chat model (only Llama prompt-guard classifiers). `openai/gpt-oss-120b`
   is the strongest Groq model that passed the tool-call test.

   The spec's example embedding model, `nvidia/nv-embedqa-e5-v5`, returned HTTP 410 (retired),
   as did several others; only the two Nemotron 3.5 embedding models answered. Both support the
   `dimensions` parameter, so both store 1,024-dimension vectors in the same columns, which is
   what scenario S13 needs (same dimension, different vector space).

## Consequences

- The process stays far below the 450 MB memory budget: no PyTorch, no LiteLLM.
- `pricing.yaml` is keyed by these model IDs; the human adds the vendors' paid list prices.
- NVIDIA's free tier is reported at about 40 requests per minute across all models, embeddings
  included. Daily budgets do not prevent bursts above that; if 429s appear in normal traffic,
  a per-minute limiter in the router will be proposed in a new ADR rather than added silently.
