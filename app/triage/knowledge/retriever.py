# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false
"""Hybrid retrieval over `triage.memory_items` (spec section 8, in-process tools).

Vector search (pgvector cosine) and keyword search (Postgres full text, any-word match) are
fused with RRF, then reordered by the reranker when one is configured. `exclude_family` drops
past incidents of one scenario family (leave-one-scenario-out evaluation).
"""

from __future__ import annotations

import re
from typing import Any

from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.llm import LLMClient
from app.common.logging import get_logger
from app.quill.rag.fusion import rrf
from app.quill.rag.retrieval import vector_literal
from app.triage.agents.ports import MemoryHit
from app.triage.knowledge.reranker import Reranker

log = get_logger(__name__)
tracer = trace.get_tracer("app.triage.knowledge")

EMBED_ALIAS = "triage-embed"
CANDIDATES = 20
EXCERPT_CHARS = 700
MAX_QUERY_WORDS = 40

_FILTER = (
    "kind = ANY(CAST(:kinds AS TEXT[])) "
    "AND (CAST(:fam AS TEXT) IS NULL OR scenario_family IS NULL OR scenario_family <> :fam)"
)
_VECTOR = text(
    f"SELECT id, kind, title, text, payload, 1 - (embedding <=> CAST(:q AS vector)) AS score "
    f"FROM triage.memory_items WHERE {_FILTER} ORDER BY embedding <=> CAST(:q AS vector) LIMIT :n"
)
_KEYWORD = text(
    f"SELECT id, kind, title, text, payload, 0.0 AS score FROM triage.memory_items "
    f"WHERE {_FILTER} AND tsv @@ websearch_to_tsquery('english', :words) "
    f"ORDER BY ts_rank_cd(tsv, websearch_to_tsquery('english', :words)) DESC LIMIT :n"
)


def any_words(query: str) -> str:
    """A websearch query matching any of the query's words (alert names are CamelCase)."""
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", query)
    words = list(dict.fromkeys(w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", spaced)))
    return " or ".join(words[:MAX_QUERY_WORDS])


class Knowledge:
    """`KnowledgePort`: `search_past_incidents` and `search_runbooks`."""

    def __init__(self, engine: AsyncEngine, llm: LLMClient, reranker: Reranker | None = None) -> None:
        self._engine = engine
        self._llm = llm
        self._reranker = reranker

    async def search_past_incidents(
        self, query: str, k: int = 4, *, exclude_family: str | None = None
    ) -> list[MemoryHit]:
        return await self.search(query, ("incident",), k, exclude_family=exclude_family)

    async def search_runbooks(self, query: str, k: int = 4) -> list[MemoryHit]:
        return await self.search(query, ("runbook", "architecture"), k)

    async def search(
        self, query: str, kinds: tuple[str, ...], k: int, *, exclude_family: str | None = None
    ) -> list[MemoryHit]:
        query = query.strip()
        if not query:
            return []
        with tracer.start_as_current_span("knowledge.search") as span:
            span.set_attributes({"kinds": ",".join(kinds), "k": k})
            vector: list[float] | None = None
            try:
                vector = (await self._llm.embed(EMBED_ALIAS, [query], input_type="query")).vectors[0]
            except Exception as exc:  # keyword search still works without embeddings
                log.warning("knowledge_embed_failed", error_type=type(exc).__name__)
            params: dict[str, Any] = {
                "kinds": list(kinds),
                "fam": exclude_family,
                "n": CANDIDATES,
                "words": any_words(query),
            }
            async with self._engine.connect() as conn:
                vec_rows = (
                    (await conn.execute(_VECTOR, {**params, "q": vector_literal(vector)})).all()
                    if vector
                    else []
                )
                kw_rows = (await conn.execute(_KEYWORD, params)).all() if params["words"] else []
            rows = {str(r[0]): r for r in [*kw_rows, *vec_rows]}  # vector rows carry the cosine score
            fused = [i for i, _ in rrf([[str(r[0]) for r in vec_rows], [str(r[0]) for r in kw_rows]])]
            ordered = [rows[i] for i in fused]
            scores = [float(r[5]) for r in ordered]
            if self._reranker is not None and ordered:
                reranked = await self._reranker.scores(query, [f"{r[2]}\n{r[3]}" for r in ordered])
                if reranked is not None:
                    pairs = sorted(zip(ordered, reranked, strict=True), key=lambda p: -p[1])
                    ordered, scores = [p[0] for p in pairs], [p[1] for p in pairs]
            hits = [
                MemoryHit(
                    id=str(r[0]),
                    kind=str(r[1]),
                    title=str(r[2]),
                    text_excerpt=str(r[3])[:EXCERPT_CHARS],
                    score=round(s, 4),
                    payload=dict(r[4] or {}),
                )
                for r, s in zip(ordered[:k], scores[:k], strict=True)
            ]
            span.set_attribute("hits", len(hits))
        return hits
