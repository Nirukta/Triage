"""Quill data access (spec sections 6 and 7).

Documents and chunks are protected by row-level security: every function here runs in a
transaction that first calls `user_scope` (or `system_scope` for trusted background work).
Conversations and messages are filtered by `user_id` in every query (SEC-10).
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.common.errors import BadRequest, NotFound
from app.common.ids import new_id
from app.quill.schemas import Conversation, Document, DocumentList, Message, Usage, UsageDay

DOC_COLUMNS = "id, title, mime, bytes, pages, status, error, tags, chunking_version, embedding_model, created_at, updated_at"
PAGE_SIZE = 50


def _document(row: Any) -> Document:
    m = row._mapping
    return Document(
        id=m["id"],
        title=m["title"],
        mime=m["mime"],
        bytes=m["bytes"],
        pages=m["pages"],
        status=m["status"],
        error=m["error"],
        tags=list(m["tags"] or []),
        chunking_version=m["chunking_version"],
        embedding_model=m["embedding_model"],
        created_at=m["created_at"],
        updated_at=m["updated_at"],
    )


def _load_json(value: Any) -> Any:
    """JSONB values arrive already decoded (SQLAlchemy registers asyncpg's JSON codecs)."""
    return value


# ---------------------------------------------------------------- users


async def upsert_user(
    conn: AsyncConnection, github_login: str, email: str | None, is_demo_visitor: bool
) -> str:
    row = (
        await conn.execute(
            text(
                "INSERT INTO quill.users (id, github_login, email, is_demo_visitor) VALUES (:id, :login, :email, :demo) "
                "ON CONFLICT (github_login) DO UPDATE SET email = COALESCE(EXCLUDED.email, quill.users.email) "
                "RETURNING id"
            ),
            {"id": new_id(), "login": github_login, "email": email, "demo": is_demo_visitor},
        )
    ).one()
    return str(row[0])


async def get_user(conn: AsyncConnection, user_id: str) -> dict[str, Any] | None:
    row = (
        await conn.execute(
            text("SELECT id, github_login, is_demo_visitor FROM quill.users WHERE id = :id"), {"id": user_id}
        )
    ).first()
    if row is None:
        return None
    return {"id": row[0], "github_login": row[1], "role": "user", "is_demo_visitor": bool(row[2])}


async def user_id_for_login(conn: AsyncConnection, github_login: str) -> str | None:
    value = await conn.scalar(text("SELECT id FROM quill.users WHERE github_login = :l"), {"l": github_login})
    return str(value) if value else None


# ---------------------------------------------------------------- documents


def encode_cursor(created_at: datetime, doc_id: str) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{doc_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        stamp, doc_id = raw.split("|", 1)
        return datetime.fromisoformat(stamp), doc_id
    except (ValueError, UnicodeDecodeError) as exc:
        raise BadRequest("Invalid cursor") from exc


async def create_document(
    conn: AsyncConnection, user_id: str, title: str, mime: str, data: bytes, tags: list[str]
) -> Document:
    doc_id = new_id()
    upload_id = new_id()
    row = (
        await conn.execute(
            text(
                "INSERT INTO quill.documents (id, user_id, title, mime, bytes, status, tags, storage_path) "
                f"VALUES (:id, :uid, :title, :mime, :bytes, 'queued', :tags, :path) RETURNING {DOC_COLUMNS}"
            ),
            {
                "id": doc_id,
                "uid": user_id,
                "title": title,
                "mime": mime,
                "bytes": len(data),
                "tags": tags,
                "path": f"uploads:{upload_id}",
            },
        )
    ).one()
    await conn.execute(
        text("INSERT INTO quill.uploads (id, document_id, bytes) VALUES (:id, :doc, :data)"),
        {"id": upload_id, "doc": doc_id, "data": data},
    )
    return _document(row)


async def list_documents(
    conn: AsyncConnection,
    q: str | None,
    tag: str | None,
    status: str | None,
    cursor: str | None,
    limit: int = PAGE_SIZE,
) -> DocumentList:
    after: tuple[datetime, str] | None = decode_cursor(cursor) if cursor else None
    rows = (
        await conn.execute(
            text(
                f"SELECT {DOC_COLUMNS} FROM quill.documents "
                "WHERE (CAST(:q AS TEXT) IS NULL OR title ILIKE '%' || :q || '%') "
                "AND (CAST(:tag AS TEXT) IS NULL OR :tag = ANY(tags)) "
                "AND (CAST(:status AS TEXT) IS NULL OR status = :status) "
                "AND (CAST(:after_at AS TIMESTAMPTZ) IS NULL OR (created_at, id) < (:after_at, :after_id)) "
                "ORDER BY created_at DESC, id DESC LIMIT :limit"
            ),
            {
                "q": q or None,
                "tag": tag or None,
                "status": status or None,
                "after_at": after[0] if after else None,
                "after_id": after[1] if after else "",
                "limit": limit + 1,
            },
        )
    ).all()
    items = [_document(r) for r in rows[:limit]]
    next_cursor = encode_cursor(items[-1].created_at, items[-1].id) if len(rows) > limit and items else None
    return DocumentList(items=items, next_cursor=next_cursor)


async def get_document(conn: AsyncConnection, doc_id: str) -> Document:
    row = (
        await conn.execute(text(f"SELECT {DOC_COLUMNS} FROM quill.documents WHERE id = :id"), {"id": doc_id})
    ).first()
    if row is None:
        raise NotFound("Document not found", {"id": doc_id})
    return _document(row)


async def document_owner(conn: AsyncConnection, doc_id: str) -> str | None:
    value = await conn.scalar(text("SELECT user_id FROM quill.documents WHERE id = :id"), {"id": doc_id})
    return str(value) if value else None


async def document_bytes(conn: AsyncConnection, doc_id: str) -> tuple[Document, bytes]:
    doc = await get_document(conn, doc_id)
    data = await conn.scalar(text("SELECT bytes FROM quill.uploads WHERE document_id = :id"), {"id": doc_id})
    if data is None:
        raise NotFound("The original file is no longer stored", {"id": doc_id})
    return doc, bytes(data)


async def delete_document(conn: AsyncConnection, doc_id: str) -> None:
    result = await conn.execute(text("DELETE FROM quill.documents WHERE id = :id"), {"id": doc_id})
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise NotFound("Document not found", {"id": doc_id})


async def set_status(
    conn: AsyncConnection, doc_id: str, status: str, error: str | None = None, **extra: Any
) -> None:
    sets = ["status = :status", "error = :error", "updated_at = now()"]
    params: dict[str, Any] = {"id": doc_id, "status": status, "error": error}
    for key in ("pages", "chunking_version", "embedding_model"):
        if key in extra:
            sets.append(f"{key} = :{key}")
            params[key] = extra[key]
    await conn.execute(text(f"UPDATE quill.documents SET {', '.join(sets)} WHERE id = :id"), params)


async def owned_ready_ids(conn: AsyncConnection, ids: list[str]) -> list[str]:
    """The subset of `ids` visible to the current user (RLS), for conversation scopes."""
    if not ids:
        return []
    rows = (
        await conn.execute(text("SELECT id FROM quill.documents WHERE id = ANY(:ids)"), {"ids": ids})
    ).all()
    return [str(r[0]) for r in rows]


# ---------------------------------------------------------------- conversations and messages


async def create_conversation(conn: AsyncConnection, user_id: str, scope: list[str]) -> Conversation:
    visible = await owned_ready_ids(conn, scope)
    if len(visible) != len(set(scope)):
        raise NotFound("One or more documents in the scope were not found")
    row = (
        await conn.execute(
            text(
                "INSERT INTO quill.conversations (id, user_id, scope_document_ids) VALUES (:id, :uid, :scope) "
                "RETURNING id, scope_document_ids, title, created_at"
            ),
            {"id": new_id(), "uid": user_id, "scope": sorted(set(scope))},
        )
    ).one()
    return Conversation(id=row[0], scope_document_ids=list(row[1]), title=row[2], created_at=row[3])


async def list_conversations(conn: AsyncConnection, user_id: str) -> list[Conversation]:
    rows = (
        await conn.execute(
            text(
                "SELECT id, scope_document_ids, title, created_at FROM quill.conversations WHERE user_id = :uid "
                "ORDER BY created_at DESC LIMIT 200"
            ),
            {"uid": user_id},
        )
    ).all()
    return [Conversation(id=r[0], scope_document_ids=list(r[1]), title=r[2], created_at=r[3]) for r in rows]


async def get_conversation(conn: AsyncConnection, user_id: str, conversation_id: str) -> Conversation:
    row = (
        await conn.execute(
            text(
                "SELECT id, scope_document_ids, title, created_at FROM quill.conversations "
                "WHERE id = :id AND user_id = :uid"
            ),
            {"id": conversation_id, "uid": user_id},
        )
    ).first()
    if row is None:
        raise NotFound("Conversation not found", {"id": conversation_id})
    return Conversation(id=row[0], scope_document_ids=list(row[1]), title=row[2], created_at=row[3])


MESSAGE_COLUMNS = (
    "id, conversation_id, role, content, citations, prompt_version, model, tokens_in, tokens_out, latency_ms, "
    "ttft_ms, retrieval_top_score, cache_hit, created_at"
)


def _message(row: Any) -> Message:
    m = row._mapping
    return Message(
        id=m["id"],
        conversation_id=m["conversation_id"],
        role=m["role"],
        content=m["content"],
        citations=_load_json(m["citations"]) or [],
        prompt_version=m["prompt_version"],
        model=m["model"],
        tokens_in=m["tokens_in"],
        tokens_out=m["tokens_out"],
        latency_ms=m["latency_ms"],
        ttft_ms=m["ttft_ms"],
        retrieval_top_score=m["retrieval_top_score"],
        cache_hit=bool(m["cache_hit"]),
        created_at=m["created_at"],
    )


async def list_messages(conn: AsyncConnection, user_id: str, conversation_id: str) -> list[Message]:
    await get_conversation(conn, user_id, conversation_id)
    rows = (
        await conn.execute(
            text(
                f"SELECT {MESSAGE_COLUMNS} FROM quill.messages WHERE conversation_id = :cid ORDER BY created_at, id"
            ),
            {"cid": conversation_id},
        )
    ).all()
    return [_message(r) for r in rows]


async def add_message(
    conn: AsyncConnection, conversation_id: str, role: str, content: str, **fields: Any
) -> str:
    message_id = new_id()
    columns = ["id", "conversation_id", "role", "content"]
    params: dict[str, Any] = {
        "id": message_id,
        "conversation_id": conversation_id,
        "role": role,
        "content": content,
    }
    for key, value in fields.items():
        columns.append(key)
        params[key] = json.dumps(value) if key == "citations" else value
    values = ", ".join(f"CAST(:{c} AS JSONB)" if c == "citations" else f":{c}" for c in columns)
    await conn.execute(text(f"INSERT INTO quill.messages ({', '.join(columns)}) VALUES ({values})"), params)
    return message_id


async def set_title_if_empty(conn: AsyncConnection, conversation_id: str, title: str) -> None:
    await conn.execute(
        text("UPDATE quill.conversations SET title = :t WHERE id = :id AND title IS NULL"),
        {"t": title[:80], "id": conversation_id},
    )


async def history(conn: AsyncConnection, conversation_id: str, limit: int = 6) -> list[dict[str, str]]:
    rows = (
        await conn.execute(
            text(
                "SELECT role, content FROM quill.messages WHERE conversation_id = :cid "
                "ORDER BY created_at DESC, id DESC LIMIT :n"
            ),
            {"cid": conversation_id, "n": limit},
        )
    ).all()
    return [{"role": str(r[0]), "content": str(r[1])} for r in reversed(rows)]


async def add_feedback(
    conn: AsyncConnection, user_id: str, message_id: str, rating: int, reason: str | None
) -> None:
    owner = await conn.scalar(
        text(
            "SELECT c.user_id FROM quill.messages m JOIN quill.conversations c ON c.id = m.conversation_id "
            "WHERE m.id = :id AND m.role = 'assistant'"
        ),
        {"id": message_id},
    )
    if owner != user_id:
        raise NotFound("Message not found", {"id": message_id})
    await conn.execute(
        text("INSERT INTO quill.feedback (id, message_id, rating, reason) VALUES (:id, :mid, :r, :reason)"),
        {"id": new_id(), "mid": message_id, "r": rating, "reason": reason},
    )


async def usage(conn: AsyncConnection, user_id: str, now: datetime | None = None) -> Usage:
    now = now or datetime.now(UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = (
        await conn.execute(
            text(
                """
                SELECT date_trunc('day', m.created_at) AS day,
                       count(*) FILTER (WHERE m.role = 'user') AS questions,
                       COALESCE(sum(COALESCE(m.tokens_in, 0) + COALESCE(m.tokens_out, 0)), 0) AS tokens
                FROM quill.messages m JOIN quill.conversations c ON c.id = m.conversation_id
                WHERE c.user_id = :uid AND m.created_at >= :since
                GROUP BY 1 ORDER BY 1
                """
            ),
            {"uid": user_id, "since": month_start},
        )
    ).all()
    documents = int(await conn.scalar(text("SELECT count(*) FROM quill.documents")) or 0)
    by_day = [UsageDay(day=r[0].date().isoformat(), questions=int(r[1]), tokens=int(r[2])) for r in rows]
    return Usage(
        questions=sum(d.questions for d in by_day),
        tokens=sum(d.tokens for d in by_day),
        documents=documents,
        by_day=by_day,
    )


async def tokens_today(conn: AsyncConnection, user_id: str) -> int:
    value = await conn.scalar(
        text(
            "SELECT COALESCE(sum(COALESCE(m.tokens_in,0) + COALESCE(m.tokens_out,0)), 0) FROM quill.messages m "
            "JOIN quill.conversations c ON c.id = m.conversation_id "
            "WHERE c.user_id = :uid AND m.created_at >= date_trunc('day', now())"
        ),
        {"uid": user_id},
    )
    return int(value or 0)
