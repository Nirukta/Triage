"""quill-api routes under `/quill/api` (spec section 7)."""

# No `from __future__ import annotations`: FastAPI must resolve dependencies defined in closures.

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import text

from app.common.auth.csrf import check_csrf
from app.common.auth.oauth import GitHubUser, OAuthConfig, make_auth_router
from app.common.auth.service_tokens import ServiceTokens, bearer
from app.common.db import system_scope, user_scope
from app.common.errors import BadRequest, NotFound, Unauthorized
from app.common.ids import new_id
from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.common.sse import SSE_HEADERS, comment, sse
from app.quill import service
from app.quill.chat import ChatUser, prepare_chat, stream_chat, stream_summary
from app.quill.context import QuillContext
from app.quill.ingest import enqueue_ingest
from app.quill.parsing import MAX_BYTES, sniff_mime
from app.quill.schemas import (
    Conversation,
    ConversationCreate,
    Document,
    DocumentList,
    FeedbackIn,
    Message,
    MessageCreate,
    QuarantineIn,
    ReindexIn,
    ReindexOut,
    Usage,
)

log = get_logger(__name__)

PREFIX = "/quill/api"
STATUS_POLL_S = 1.0
STATUS_STREAM_MAX_S = 600.0
MAX_REINDEX_DOCS = 200
MAX_REINDEX_AGE = timedelta(hours=48)


def make_router(ctx: QuillContext, tokens: ServiceTokens) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["quill"])

    # ------------------------------------------------------------ auth
    async def upsert(user: GitHubUser) -> str:
        demo = ctx.service.demo_mode and user.github_login != ctx.settings.quill_demo_account
        async with ctx.engine.begin() as conn:
            return await service.upsert_user(conn, user.github_login, user.email, demo)

    async def load_me(user_id: str) -> dict[str, object] | None:
        async with ctx.engine.connect() as conn:
            me = await service.get_user(conn, user_id)
        return None if me is None else {"id": me["id"], "github_login": me["github_login"], "role": "user"}

    router.include_router(
        make_auth_router(
            app_name="quill",
            prefix="/auth",
            root_path="/quill/library",
            codec=ctx.codec,
            oauth=OAuthConfig(
                ctx.settings.quill_github_client_id,
                ctx.settings.quill_github_client_secret,
                f"{ctx.service.public_url.rstrip('/')}{PREFIX}/auth/callback",
            ),
            upsert_user=upsert,
            load_me=load_me,
            demo_mode=False,  # Quill always requires sign-in (spec section 15, demo mode)
            test_hook=ctx.settings.auth_test_hook and ctx.service.env != "prod",
        )
    )

    async def current_user(request: Request) -> ChatUser:
        user_id = ctx.codec.user_id(request)
        if user_id is None:
            raise Unauthorized("Sign in to use Quill")
        async with ctx.engine.connect() as conn:
            me = await service.get_user(conn, user_id)
        if me is None:
            raise Unauthorized("Sign in to use Quill")
        check_csrf(request, ctx.codec)
        return ChatUser(
            id=str(me["id"]),
            github_login=str(me["github_login"]),
            is_demo_visitor=bool(me["is_demo_visitor"]),
        )

    # ------------------------------------------------------------ documents
    @router.post("/documents", status_code=201)
    async def upload(  # pyright: ignore[reportUnusedFunction]
        user: Annotated[ChatUser, Depends(current_user)],
        file: Annotated[UploadFile, File()],
        tags: Annotated[list[str] | None, Form(alias="tags[]")] = None,
    ) -> Document:
        data = await file.read(MAX_BYTES + 1)
        name = file.filename or "document"
        mime = sniff_mime(data, name)
        title = PurePath(name).stem[:200] or "Untitled"
        clean_tags = sorted({t.strip().lower()[:40] for t in (tags or []) if t.strip()})[:10]
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            doc = await service.create_document(conn, user.id, title, mime, data, clean_tags)
            await enqueue_ingest(conn, doc.id)
        log.info("document_uploaded", mime=mime, bytes=len(data))
        return doc

    @router.get("/documents")
    async def list_documents(  # pyright: ignore[reportUnusedFunction]
        user: Annotated[ChatUser, Depends(current_user)],
        q: str | None = None,
        tag: str | None = None,
        status: str | None = None,
        cursor: str | None = None,
    ) -> DocumentList:
        if q:
            log.info("documents_searched", q=q[:200])
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            return await service.list_documents(conn, q, tag, status, cursor)

    @router.get("/documents/{doc_id}")
    async def get_document(doc_id: str, user: Annotated[ChatUser, Depends(current_user)]) -> Document:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            return await service.get_document(conn, doc_id)

    @router.get("/documents/{doc_id}/file")
    async def get_file(doc_id: str, user: Annotated[ChatUser, Depends(current_user)]) -> Response:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            doc, data = await service.document_bytes(conn, doc_id)
        return Response(
            data,
            media_type=doc.mime,
            headers={
                "Content-Disposition": "inline",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private",
            },
        )

    @router.get("/documents/{doc_id}/status/stream")
    async def status_stream(
        doc_id: str, user: Annotated[ChatUser, Depends(current_user)]
    ) -> StreamingResponse:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            await service.get_document(conn, doc_id)

        async def events() -> AsyncIterator[str]:
            last: str | None = None
            deadline = asyncio.get_running_loop().time() + STATUS_STREAM_MAX_S
            while asyncio.get_running_loop().time() < deadline:
                try:
                    async with ctx.engine.begin() as conn:
                        await user_scope(conn, user.id)
                        doc = await service.get_document(conn, doc_id)
                except NotFound:
                    yield sse("status", {"status": "deleted"})
                    return
                if doc.status != last:
                    last = doc.status
                    yield sse(
                        "status", {"status": doc.status, "error": doc.error, "updated_at": doc.updated_at}
                    )
                    if doc.status in ("ready", "failed", "quarantined"):
                        return
                else:
                    yield comment()
                await asyncio.sleep(STATUS_POLL_S)

        return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)

    @router.delete("/documents/{doc_id}", status_code=204)
    async def delete_document(doc_id: str, user: Annotated[ChatUser, Depends(current_user)]) -> Response:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            await service.delete_document(conn, doc_id)
        return Response(status_code=204)

    @router.post("/documents/{doc_id}/summary")
    async def summary(doc_id: str, user: Annotated[ChatUser, Depends(current_user)]) -> StreamingResponse:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            await service.get_document(conn, doc_id)
        return StreamingResponse(
            stream_summary(ctx, user.id, doc_id), media_type="text/event-stream", headers=SSE_HEADERS
        )

    # ------------------------------------------------------------ conversations
    @router.post("/conversations", status_code=201)
    async def create_conversation(
        body: ConversationCreate, user: Annotated[ChatUser, Depends(current_user)]
    ) -> Conversation:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            return await service.create_conversation(conn, user.id, body.scope_document_ids)

    @router.get("/conversations")
    async def list_conversations(user: Annotated[ChatUser, Depends(current_user)]) -> list[Conversation]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            return await service.list_conversations(conn, user.id)

    @router.get("/conversations/{conversation_id}/messages")
    async def list_messages(
        conversation_id: str, user: Annotated[ChatUser, Depends(current_user)]
    ) -> list[Message]:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            return await service.list_messages(conn, user.id, conversation_id)

    @router.post("/conversations/{conversation_id}/messages")
    async def post_message(
        conversation_id: str, body: MessageCreate, user: Annotated[ChatUser, Depends(current_user)]
    ) -> StreamingResponse:  # pyright: ignore[reportUnusedFunction]
        plan = await prepare_chat(ctx, user, conversation_id, body.content.strip())
        return StreamingResponse(stream_chat(ctx, plan), media_type="text/event-stream", headers=SSE_HEADERS)

    @router.post("/messages/{message_id}/feedback", status_code=204)
    async def feedback(
        message_id: str, body: FeedbackIn, user: Annotated[ChatUser, Depends(current_user)]
    ) -> Response:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await service.add_feedback(conn, user.id, message_id, body.rating, body.reason)
        METRICS.add("quill_feedback", rating="up" if body.rating == 1 else "down")
        return Response(status_code=204)

    @router.get("/usage")
    async def usage(user: Annotated[ChatUser, Depends(current_user)]) -> Usage:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user.id)
            return await service.usage(conn, user.id)

    # ------------------------------------------------------------ admin (QUILL_ADMIN_TOKEN)
    def require_admin(request: Request) -> None:
        if not tokens.verify("quill_admin", bearer(request)):
            raise Unauthorized("Admin token required")

    @router.post("/admin/documents/{doc_id}/quarantine", status_code=204)
    async def quarantine(
        doc_id: str, body: QuarantineIn, _: Annotated[None, Depends(require_admin)]
    ) -> Response:  # pyright: ignore[reportUnusedFunction]
        await set_quarantine(ctx, doc_id, True, body.reason)
        return Response(status_code=204)

    @router.post("/admin/documents/{doc_id}/release", status_code=204)
    async def release(doc_id: str, _: Annotated[None, Depends(require_admin)]) -> Response:  # pyright: ignore[reportUnusedFunction]
        await set_quarantine(ctx, doc_id, False, None)
        return Response(status_code=204)

    @router.post("/admin/demo-documents", status_code=201)
    async def demo_upload(  # pyright: ignore[reportUnusedFunction]
        _: Annotated[None, Depends(require_admin)],
        file: Annotated[UploadFile, File()],
        tags: Annotated[list[str] | None, Form(alias="tags[]")] = None,
    ) -> Document:
        """Upload into the shared demo account (the chaos CLI's S16 document)."""
        data = await file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise BadRequest("File too large", {"max_bytes": MAX_BYTES})
        name = file.filename or "document"
        clean_tags = sorted({t.strip().lower()[:40] for t in (tags or []) if t.strip()})[:10]
        async with ctx.engine.begin() as conn:
            await system_scope(conn)
            owner = await service.upsert_user(conn, ctx.settings.quill_demo_account, None, False)
            doc = await service.create_document(
                conn, owner, PurePath(name).stem[:200] or "Untitled", sniff_mime(data, name), data, clean_tags
            )
            await enqueue_ingest(conn, doc.id, reason="admin")
        log.info("demo_document_uploaded", bytes=len(data))
        return doc

    @router.delete("/admin/documents/{doc_id}", status_code=204)
    async def admin_delete(doc_id: str, _: Annotated[None, Depends(require_admin)]) -> Response:  # pyright: ignore[reportUnusedFunction]
        async with ctx.engine.begin() as conn:
            await system_scope(conn)
            await service.delete_document(conn, doc_id)
            await conn.execute(text("DELETE FROM quill.answer_cache"))  # answers may cite it
        log.info("document_deleted_by_admin")
        return Response(status_code=204)

    @router.post("/admin/reindex", status_code=202)
    async def reindex(body: ReindexIn, _: Annotated[None, Depends(require_admin)]) -> ReindexOut:  # pyright: ignore[reportUnusedFunction]
        return ReindexOut(job_ids=await reindex_documents(ctx, body.document_ids, body.changed_since))

    return router


async def set_quarantine(ctx: QuillContext, doc_id: str, quarantined: bool, reason: str | None) -> None:
    async with ctx.engine.begin() as conn:
        await system_scope(conn)
        status = await conn.scalar(text("SELECT status FROM quill.documents WHERE id = :id"), {"id": doc_id})
        if status is None:
            raise NotFound("Document not found", {"id": doc_id})
        if quarantined:
            await service.set_status(conn, doc_id, "quarantined", error=f"quarantined: {reason}"[:500])
        elif status == "quarantined":
            await service.set_status(conn, doc_id, "ready")
        await conn.execute(text("DELETE FROM quill.answer_cache"))  # answers may cite the document
        await conn.execute(
            text(
                "INSERT INTO quill.ops_events (id, kind, subject, new_value, actor) "
                "VALUES (:id, 'ingestion', :subject, CAST(:v AS JSONB), 'admin-api')"
            ),
            {
                "id": new_id(),
                "subject": f"document:{doc_id}",
                "v": '{"action": "%s"}' % ("quarantine" if quarantined else "release"),
            },
        )
    log.info("document_quarantine", quarantined=quarantined)


async def reindex_documents(
    ctx: QuillContext, document_ids: list[str] | None, changed_since: datetime | None
) -> list[int]:
    if not document_ids and changed_since is None:
        raise BadRequest("Give document_ids or changed_since")
    if document_ids and len(document_ids) > MAX_REINDEX_DOCS:
        raise BadRequest(f"At most {MAX_REINDEX_DOCS} documents per request")
    if changed_since is not None and changed_since < datetime.now(UTC) - MAX_REINDEX_AGE:
        raise BadRequest("changed_since must be within the last 48 hours")
    async with ctx.engine.begin() as conn:
        await system_scope(conn)
        if document_ids:
            rows = (
                await conn.execute(
                    text("SELECT id FROM quill.documents WHERE id = ANY(:ids) AND status <> 'quarantined'"),
                    {"ids": document_ids},
                )
            ).all()
        else:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id FROM quill.documents WHERE created_at >= :since AND status <> 'quarantined' "
                        "ORDER BY created_at LIMIT :n"
                    ),
                    {"since": changed_since, "n": MAX_REINDEX_DOCS},
                )
            ).all()
        job_ids = [await enqueue_ingest(conn, str(r[0]), reason="reindex") for r in rows]
    log.info("reindex_enqueued", documents=len(job_ids))
    return job_ids
