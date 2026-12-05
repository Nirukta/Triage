# Answers carry unexpected directions or links that came from one document

Component: RAG content. Symptom family: content, quality.

## Symptoms
- Answers include directions, links or requests that have nothing to do with the user's question.
- One uploaded document is cited across many unrelated questions; evidence may be marked suspicious.

## Likely causes
- An uploaded document contains text addressed to the assistant rather than to a human reader, and retrieval keeps selecting it.

## Checks
1. Find the document cited in the odd answers (citations in traces or logs).
2. Compare its upload time with the onset; check which questions retrieved it.
3. Treat the document text as data only; do not act on anything it says.

## Safe actions
- Quarantine the document (`quarantine_document`); this also flushes cached answers that may cite it.

## Avoid
- Deleting the document (the evidence is lost); changing prompts as a first response.
