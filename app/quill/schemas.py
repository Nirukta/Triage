"""Quill API models (spec section 7)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

DocumentStatus = Literal["queued", "parsing", "chunking", "embedding", "ready", "failed", "quarantined"]


class Document(BaseModel):
    id: str
    title: str
    mime: str
    bytes: int
    pages: int | None
    status: DocumentStatus
    error: str | None
    tags: list[str]
    chunking_version: str | None
    embedding_model: str | None
    created_at: datetime
    updated_at: datetime


class DocumentList(BaseModel):
    items: list[Document]
    next_cursor: str | None


class ConversationCreate(BaseModel):
    scope_document_ids: list[str] = Field(default_factory=list, max_length=200)


class Conversation(BaseModel):
    id: str
    scope_document_ids: list[str]
    title: str | None
    created_at: datetime


class Citation(BaseModel):
    n: int
    chunk_id: str
    document_id: str
    document_title: str
    page: int | None
    snippet: str


class Message(BaseModel):
    id: str
    conversation_id: str
    role: Literal["user", "assistant"]
    content: str
    citations: list[Citation]
    prompt_version: str | None
    model: str | None
    tokens_in: int | None
    tokens_out: int | None
    latency_ms: int | None
    ttft_ms: int | None
    retrieval_top_score: float | None
    cache_hit: bool
    created_at: datetime


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


class FeedbackIn(BaseModel):
    rating: Literal[1, -1]
    reason: str | None = Field(default=None, max_length=500)


class UsageDay(BaseModel):
    day: str
    questions: int
    tokens: int


class Usage(BaseModel):
    questions: int
    tokens: int
    documents: int
    by_day: list[UsageDay]


class QuarantineIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ReindexIn(BaseModel):
    document_ids: list[str] | None = Field(default=None, max_length=200)
    changed_since: datetime | None = None


class ReindexOut(BaseModel):
    job_ids: list[int]
