"""Ingestion jobs (quill-worker, spec section 16): parse → chunk → embed → store.

Status moves `queued → parsing → chunking → embedding → ready` (or `failed`). Parse failures are
final (bad file); embedding failures raise so the job queue retries with backoff, leaving the
document in `embedding` (scenario S14). The original bytes stay in `quill.uploads`: they back the
`/file` endpoint (PDF.js) and re-indexing (ADR 0008).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from opentelemetry import trace
from sqlalchemy import text

from app.common.db import system_scope
from app.common.jobs import QUILL_QUEUE, Job, enqueue
from app.common.llm import LLMCallError
from app.common.logging import get_logger
from app.common.runner import with_trace
from app.quill import service
from app.quill.context import QuillContext
from app.quill.faults import maybe_leak
from app.quill.parsing import ParseFailed, parse
from app.quill.rag.chunking import chunk_sections
from app.quill.rag.retrieval import vector_literal

log = get_logger(__name__)
tracer = trace.get_tracer("app.quill.ingest")

INGEST = "quill.ingest"
EMBED_BATCH = 32
PAUSE_RETRY = timedelta(seconds=60)


async def enqueue_ingest(conn: Any, document_id: str, reason: str = "upload") -> int:
    return await enqueue(
        conn, QUILL_QUEUE, INGEST, with_trace({"document_id": document_id, "reason": reason})
    )


async def handle_ingest(ctx: QuillContext, job: Job) -> None:
    await ingest_document(ctx, str(job.payload["document_id"]), str(job.payload.get("reason", "upload")))


async def ingest_document(ctx: QuillContext, document_id: str, reason: str = "upload") -> None:
    if await ctx.ops.enabled("ingestion_paused"):
        async with ctx.engine.begin() as conn:
            await enqueue(
                conn,
                QUILL_QUEUE,
                INGEST,
                with_trace({"document_id": document_id, "reason": reason}),
                PAUSE_RETRY,
            )
        log.info("ingestion_deferred", reason="ingestion_paused")
        return
    await maybe_leak(ctx.ops)

    async with ctx.engine.begin() as conn:
        await system_scope(conn)
        try:
            doc, data = await service.document_bytes(conn, document_id)
        except Exception:
            log.warning("ingest_document_missing")
            return
        if doc.status == "quarantined":
            return
        await service.set_status(conn, document_id, "parsing")

    with tracer.start_as_current_span("ingest.parse") as span:
        span.set_attribute("mime", doc.mime)
        try:
            parsed = await parse(data, doc.mime)
        except ParseFailed as exc:
            await _fail(ctx, document_id, str(exc))
            return
    if not parsed.sections:
        await _fail(ctx, document_id, "No text could be extracted from this file")
        return

    size = int(await ctx.ops.config("rag.chunk_size"))
    overlap = int(await ctx.ops.config("rag.chunk_overlap"))
    version = str(await ctx.ops.config("rag.chunking_version"))
    embed_alias = str(await ctx.ops.config("model.embed"))
    await _status(ctx, document_id, "chunking", pages=parsed.pages)
    with tracer.start_as_current_span("ingest.chunk") as span:
        chunks = chunk_sections(parsed.sections, size=size, overlap=overlap)
        span.set_attributes({"chunking_version": version, "chunks": len(chunks)})

    await _status(ctx, document_id, "embedding")
    vectors: list[list[float]] = []
    for start in range(0, len(chunks), EMBED_BATCH):
        batch = chunks[start : start + EMBED_BATCH]
        with tracer.start_as_current_span("ingest.embed") as span:
            span.set_attribute("batch_size", len(batch))
            try:
                result = await ctx.llm.embed(embed_alias, [c.text for c in batch], input_type="passage")
            except LLMCallError as exc:
                log.error(
                    "embed_failed",
                    alias=embed_alias,
                    status=exc.upstream_status,
                    error_type=type(exc).__name__,
                )
                raise
        vectors.extend(result.vectors)

    async with ctx.engine.begin() as conn:
        await system_scope(conn)
        owner = await service.document_owner(conn, document_id)
        if owner is None:
            return  # deleted while embedding
        await conn.execute(text("DELETE FROM quill.chunks WHERE document_id = :id"), {"id": document_id})
        if chunks:
            await conn.execute(
                text(
                    "INSERT INTO quill.chunks (id, document_id, user_id, ord, text, tokens, page, section, embedding, "
                    "embedding_model) VALUES (:id, :doc, :uid, :ord, :text, :tokens, :page, :section, "
                    "CAST(:embedding AS vector), :model)"
                ),
                [
                    {
                        "id": f"{document_id}:{c.ord}",
                        "doc": document_id,
                        "uid": owner,
                        "ord": c.ord,
                        "text": c.text,
                        "tokens": c.tokens,
                        "page": c.page,
                        "section": c.section,
                        "embedding": vector_literal(v),
                        "model": embed_alias,
                    }
                    for c, v in zip(chunks, vectors, strict=True)
                ],
            )
        await service.set_status(
            conn, document_id, "ready", chunking_version=version, embedding_model=embed_alias
        )
    log.info("document_ready", chunks=len(chunks), chunking_version=version, reason=reason)


async def _status(ctx: QuillContext, document_id: str, status: str, **extra: Any) -> None:
    async with ctx.engine.begin() as conn:
        await system_scope(conn)
        await service.set_status(conn, document_id, status, **extra)


async def _fail(ctx: QuillContext, document_id: str, error: str) -> None:
    async with ctx.engine.begin() as conn:
        await system_scope(conn)
        await service.set_status(conn, document_id, "failed", error=error[:500])
    log.warning("ingest_failed", error=error[:200])
