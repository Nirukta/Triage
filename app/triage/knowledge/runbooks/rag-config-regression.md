# Answer quality drops after a retrieval configuration change

Component: RAG configuration (chunking, top_k, embedding model). Symptom family: quality.

## Symptoms
- Groundedness falls; "not found in your documents" answers and thumbs-down feedback rise.
- `retrieval_top_score_p50` drops: retrieved chunks match the question less well.
- Latency and error rates are normal.

## Likely causes
- A change to chunk size, overlap or chunking version, especially if documents were re-chunked.
- The embedding model was switched without re-indexing, so query and document vectors no longer share a space.
- `rag.top_k` lowered too far.

## Checks
1. `list_config_changes` for `rag.*` and `model.embed` keys near the onset.
2. `get_quality_signals`: groundedness, not-found share and retrieval score before and after.
3. Whether re-chunking or reindex jobs ran (ingestion events).

## Safe actions
- Revert the changed key to its previous version (`revert_config`). If documents were re-chunked, a reindex of the affected documents may also be needed afterwards.

## Avoid
- Switching the chat model: the problem is in retrieval, not generation.
