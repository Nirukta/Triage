"""SEC-10 (per-user isolation in Quill) and SEC-15 (append-only audit log), at the database and the API.

The engine runs as the app role (`app_runtime`, set on every connection), so row-level security
and the audit grants apply exactly as in production.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.auth.csrf import HEADER
from app.common.auth.sessions import SessionCodec
from app.common.db import system_scope, user_scope
from app.common.ids import new_id
from app.common.settings import ServiceSettings
from app.main import create_app
from app.quill import service as quill_service
from app.quill.rag.retrieval import retrieve
from app.wiring import build_services

pytestmark = pytest.mark.integration

SECRET = "isolation-session-secret-" + "y" * 40
MARKER = "zebracrossing isolation marker"
VECTOR = [0.0] * 1023 + [1.0]


@dataclass
class TwoUsers:
    alice: str
    bob: str
    doc: str


@pytest.fixture
async def two_users(engine: AsyncEngine) -> AsyncIterator[TwoUsers]:
    tag = new_id()[-8:]
    async with engine.begin() as conn:
        alice = await quill_service.upsert_user(conn, f"iso-alice-{tag}", None, False)
        bob = await quill_service.upsert_user(conn, f"iso-bob-{tag}", None, False)
    async with engine.begin() as conn:
        await user_scope(conn, alice)
        doc = await quill_service.create_document(
            conn, alice, f"iso-{tag}", "text/plain", MARKER.encode(), []
        )
        await conn.execute(text("UPDATE quill.documents SET status = 'ready' WHERE id = :d"), {"d": doc.id})
        await conn.execute(
            text(
                "INSERT INTO quill.chunks (id, document_id, user_id, ord, text, tokens, embedding, embedding_model) "
                "VALUES (:id, :d, :u, 0, :t, 4, CAST(:v AS vector), 'test')"
            ),
            {"id": new_id(), "d": doc.id, "u": alice, "t": MARKER, "v": str(VECTOR)},
        )
    try:
        yield TwoUsers(alice, bob, doc.id)
    finally:
        async with engine.begin() as conn:
            await system_scope(conn)
            await conn.execute(text("DELETE FROM quill.documents WHERE id = :d"), {"d": doc.id})
            await conn.execute(text("DELETE FROM quill.users WHERE id = ANY(:ids)"), {"ids": [alice, bob]})


async def test_rls_hides_other_users_documents_and_chunks(engine: AsyncEngine, two_users: TwoUsers) -> None:
    async with engine.begin() as conn:
        await user_scope(conn, two_users.alice)
        own = await retrieve(conn, VECTOR, MARKER, [], 5)
        assert any(s.document_id == two_users.doc for s in own.sources), "the owner must find the chunk"

    async with engine.begin() as conn:
        await user_scope(conn, two_users.bob)
        docs = await conn.scalar(
            text("SELECT count(*) FROM quill.documents WHERE id = :d"), {"d": two_users.doc}
        )
        assert docs == 0
        for scope in ([], [two_users.doc]):
            other = await retrieve(conn, VECTOR, MARKER, scope, 5)
            assert all(s.document_id != two_users.doc for s in other.sources), scope

    async with engine.begin() as conn:  # no scope at all: nothing is visible
        docs = await conn.scalar(
            text("SELECT count(*) FROM quill.documents WHERE id = :d"), {"d": two_users.doc}
        )
        assert docs == 0

    async with engine.begin() as conn:  # and a user cannot write rows for someone else
        await user_scope(conn, two_users.bob)
        with pytest.raises(DBAPIError):
            await quill_service.create_document(conn, two_users.alice, "forged", "text/plain", b"x", [])


async def test_api_returns_404_for_other_users_documents(
    engine: AsyncEngine, database_url: str, monkeypatch: pytest.MonkeyPatch, two_users: TwoUsers
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SESSION_SECRET_QUILL", SECRET)
    monkeypatch.setenv("SESSION_SECRET_TRIAGE", SECRET)
    service = ServiceSettings(env="test")
    app = create_app(service, services=build_services(service, engine=engine))
    codec = SessionCodec("quill", SECRET, secure=False)

    async def as_user(user_id: str, method: str, path: str) -> int:
        session, csrf = codec.issue(user_id)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            cookies={codec.session_cookie: session, codec.csrf_cookie: csrf},
        ) as client:
            return (await client.request(method, path, headers={HEADER: csrf})).status_code

    doc = f"/quill/api/documents/{two_users.doc}"
    assert await as_user(two_users.alice, "GET", doc) == 200
    assert await as_user(two_users.bob, "GET", doc) == 404
    assert await as_user(two_users.bob, "GET", f"{doc}/file") == 404
    assert await as_user(two_users.bob, "DELETE", doc) == 404
    assert await as_user(two_users.alice, "GET", doc) == 200, "bob's delete must not have touched it"


async def test_audit_log_is_append_only_for_the_app_role(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        audit_id = await conn.scalar(
            text(
                "INSERT INTO triage.audit_log (actor, action, target) VALUES ('sec-15', 'test', 'x') RETURNING id"
            )
        )
    for sql in (
        "UPDATE triage.audit_log SET action = 'tampered' WHERE id = :id",
        "DELETE FROM triage.audit_log WHERE id = :id",
        "TRUNCATE triage.audit_log",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with engine.begin() as conn:
                await conn.execute(text(sql), {"id": audit_id})
    async with engine.connect() as conn:
        action = await conn.scalar(
            text("SELECT action FROM triage.audit_log WHERE id = :id"), {"id": audit_id}
        )
    assert action == "test"
