"""Quill's admin operations behind the admin token, for in-process callers (the executor).

The HTTP routes in `app/quill/routes.py` check the same token. In-process calls go through this
class so the token is checked even without HTTP, exactly like `QuillOps` for quill-ops writes.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import text

from app.common.auth.service_tokens import ServiceTokens
from app.common.db import system_scope
from app.common.errors import Unauthorized
from app.quill.context import QuillContext
from app.quill.routes import reindex_documents, set_quarantine


class QuillAdmin:
    def __init__(self, ctx: QuillContext, tokens: ServiceTokens) -> None:
        self._ctx = ctx
        self._tokens = tokens

    def _require(self, token: str | None) -> None:
        if not self._tokens.verify("quill_admin", token):
            raise Unauthorized("Admin token required")

    async def document_exists(self, token: str | None, doc_id: str) -> bool:
        self._require(token)
        async with self._ctx.engine.begin() as conn:
            await system_scope(conn)
            found = await conn.scalar(text("SELECT 1 FROM quill.documents WHERE id = :id"), {"id": doc_id})
        return found is not None

    async def quarantine(self, token: str | None, doc_id: str, reason: str) -> None:
        self._require(token)
        await set_quarantine(self._ctx, doc_id, True, reason)

    async def release(self, token: str | None, doc_id: str) -> None:
        self._require(token)
        await set_quarantine(self._ctx, doc_id, False, None)

    async def reindex(
        self, token: str | None, document_ids: list[str] | None, changed_since: datetime | None
    ) -> list[int]:
        self._require(token)
        return await reindex_documents(self._ctx, document_ids, changed_since)
