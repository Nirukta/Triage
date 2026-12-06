"""Hybrid retrieval: pgvector cosine search + Postgres full-text search, fused with RRF.

Runs inside the caller's transaction, after `user_scope` (row-level security), and only over
documents that are `ready` (quarantined documents are excluded). An empty scope means every
document the user owns. Spans: `rag.retrieve`, `rag.vector_search`, `rag.keyword_search`,
`rag.fuse`. With the `debug_logging` flag on (scenario S08) every candidate is logged as
`debug_chunk` (ids and scores only, never text).
"""

from __future__ import annotations

from dataclasses import dataclass

from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.quill.rag.fusion import rrf
from app.quill.rag.prompts import SourceChunk

log = get_logger(__name__)
tracer = trace.get_tracer("app.quill.rag")

CANDIDATES = 30

_VECTOR = text(
    """
    SELECT c.id, c.document_id, d.title, c.page, c.section, c.text,
           1 - (c.embedding <=> CAST(:q AS vector)) AS score
    FROM quill.chunks c JOIN quill.documents d ON d.id = c.document_id
    WHERE d.status = 'ready' AND (cardinality(CAST(:scope AS TEXT[])) = 0 OR c.document_id = ANY(:scope))
    ORDER BY c.embedding <=> CAST(:q AS vector)
    LIMIT :n
    """
)
_KEYWORD = text(
    """
    SELECT c.id, c.document_id, d.title, c.page, c.section, c.text,
           1 - (c.embedding <=> CAST(:q AS vector)) AS score
    FROM quill.chunks c JOIN quill.documents d ON d.id = c.document_id
    WHERE d.status = 'ready' AND (cardinality(CAST(:scope AS TEXT[])) = 0 OR c.document_id = ANY(:scope))
      AND c.tsv @@ websearch_to_tsquery('english', :text)
    ORDER BY ts_rank_cd(c.tsv, websearch_to_tsquery('english', :text)) DESC
    LIMIT :n
    """
)


@dataclass(frozen=True)
class Retrieval:
    sources: list[SourceChunk]
    top_score: float  # highest cosine similarity among the returned chunks (0 when none)


def vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in vector) + "]"


async def retrieve(
    conn: AsyncConnection,
    query_vector: list[float],
    query_text: str,
    scope: list[str],
    top_k: int,
    *,
    debug: bool = False,
) -> Retrieval:
    with tracer.start_as_current_span("rag.retrieve") as span:
        span.set_attributes({"top_k": top_k, "scope_size": len(scope)})
        params = {"q": vector_literal(query_vector), "scope": scope, "n": CANDIDATES, "text": query_text}
        with tracer.start_as_current_span("rag.vector_search"):
            vector_rows = (await conn.execute(_VECTOR, params)).all()
        with tracer.start_as_current_span("rag.keyword_search"):
            keyword_rows = (await conn.execute(_KEYWORD, params)).all() if query_text.strip() else []
        with tracer.start_as_current_span("rag.fuse"):
            by_id = {str(r[0]): r for r in [*vector_rows, *keyword_rows]}
            fused = rrf([[str(r[0]) for r in vector_rows], [str(r[0]) for r in keyword_rows]], limit=top_k)
        if debug:
            for rank, row in enumerate(vector_rows, start=1):
                log.info(
                    "debug_chunk", stage="vector", rank=rank, chars=len(str(row[5])), score=float(row[6])
                )
            for rank, row in enumerate(keyword_rows, start=1):
                log.info(
                    "debug_chunk", stage="keyword", rank=rank, chars=len(str(row[5])), score=float(row[6])
                )
        sources = [
            SourceChunk(
                chunk_id=str(r[0]),
                document_id=str(r[1]),
                document_title=str(r[2]),
                page=r[3],
                section=r[4],
                text=str(r[5]),
                score=float(r[6]),
            )
            for r in (by_id[cid] for cid, _ in fused)
        ]
        top_score = max((s.score for s in sources), default=0.0)
        span.set_attribute("top_score", top_score)
    if sources:
        METRICS.record("quill_retrieval_top_score", max(0.0, min(1.0, top_score)))
    return Retrieval(sources=sources, top_score=top_score)
