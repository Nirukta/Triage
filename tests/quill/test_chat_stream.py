"""A model that returns no text must give an error event, never a stored or cached blank answer."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from app.quill import chat
from app.quill.context import QuillContext
from app.quill.rag.prompts import SourceChunk


async def _blank(*_: Any, **__: Any) -> AsyncIterator[str]:
    yield " \n"


@asynccontextmanager
async def _begin() -> AsyncIterator[AsyncMock]:
    yield AsyncMock()


async def test_blank_answer_is_an_error_and_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    source = cast(SourceChunk, SimpleNamespace(n=1, chunk_id="c1", title="Doc", text="Text", page=1))
    retrieval = SimpleNamespace(sources=[source], top_score=0.5)
    add_message = AsyncMock()
    monkeypatch.setattr(chat, "user_scope", AsyncMock())
    monkeypatch.setattr(chat, "retrieve", AsyncMock(return_value=retrieval))
    monkeypatch.setattr(chat, "chat_messages", lambda *_: [])
    monkeypatch.setattr(chat.service, "add_message", add_message)
    cache = SimpleNamespace(get=AsyncMock(return_value=None), put=AsyncMock())
    ctx = cast(
        QuillContext,
        SimpleNamespace(
            cache=cache,
            engine=SimpleNamespace(begin=_begin),
            ops=SimpleNamespace(enabled=AsyncMock(return_value=False)),
            llm=SimpleNamespace(
                embed=AsyncMock(return_value=SimpleNamespace(vectors=[[0.0]])), chat_stream=_blank
            ),
        ),
    )
    plan = chat.ChatPlan(
        user=chat.ChatUser(id="u", github_login="u", is_demo_visitor=False),
        conversation_id="c",
        scope=[],
        question="Q?",
        history=[],
        started=0.0,
        extra={"embed_alias": "quill-embed"},
    )

    events = [e async for e in chat.stream_chat(ctx, plan)]

    assert "event: error" in events[-1]
    assert "empty answer" in events[-1]
    cache.put.assert_not_awaited()
    add_message.assert_not_awaited()
