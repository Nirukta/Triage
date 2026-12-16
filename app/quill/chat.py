"""Chat and summary streaming (spec section 7).

`prepare_chat` runs before the response starts, so rate limits and unknown conversations are
normal HTTP errors (429 / 404). `stream_chat` then yields SSE: `token` events `{text}` and a
final `done` event `{message_id, citations[], tokens_in, tokens_out, latency_ms, ttft_ms,
retrieval_top_score, cache_hit}` (or `error`).

Behaviour:
- Answer cache first (key includes the scope). A hit streams the stored answer.
- Hybrid retrieval over the conversation's scope; no sources means the "not found" answer
  without calling the LLM.
- Model: `fallback-chat` when `llm.fallback_enabled`, else `model.chat` (default `quill-chat`).
- URLs not present in the sources are removed while streaming and from the stored answer
  (SEC-13).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from opentelemetry import trace

from app.common.db import user_scope
from app.common.errors import DomainError, RateLimited, UpstreamError
from app.common.llm import StreamStats
from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.common.sse import sse
from app.quill import ratelimit, service
from app.quill.context import QuillContext
from app.quill.rag.cache import cache_key
from app.quill.rag.prompts import (
    SourceChunk,
    StreamingUrlFilter,
    allowed_urls,
    chat_messages,
    citations,
    filter_urls,
    is_not_found,
    summary_messages,
)
from app.quill.rag.retrieval import retrieve
from app.quill_ops.baseline import NOT_FOUND_TEXT

log = get_logger(__name__)
tracer = trace.get_tracer("app.quill.chat")

CACHE_STREAM_STEP = 24
SUMMARY_CONTEXT_TOKENS = 3000
_background: set[asyncio.Task[Any]] = set()


@dataclass
class ChatUser:
    id: str
    github_login: str
    is_demo_visitor: bool


@dataclass
class ChatPlan:
    user: ChatUser
    conversation_id: str
    scope: list[str]
    question: str
    history: list[dict[str, str]]
    started: float
    prompt_template: str = ""
    prompt_version: str = ""
    model_alias: str = ""
    top_k: int = 6
    key: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


async def prepare_chat(ctx: QuillContext, user: ChatUser, conversation_id: str, question: str) -> ChatPlan:
    started = time.perf_counter()
    async with ctx.engine.begin() as conn:
        await user_scope(conn, user.id)
        conversation = await service.get_conversation(conn, user.id, conversation_id)
        if user.is_demo_visitor:
            await ratelimit.hit(conn, f"qd:{user.id}", ctx.settings.demo_questions_per_day, timedelta(days=1))
        # The shared loadgen account is paced by LOADGEN_QUESTIONS_PER_HOUR and capped by the
        # per-alias LLM daily budgets; per-user limits would starve the detector's baseline.
        if user.github_login != ctx.settings.quill_demo_account:
            await ratelimit.hit(conn, f"qh:{user.id}", ctx.settings.questions_per_hour, timedelta(hours=1))
            if await service.tokens_today(conn, user.id) >= ctx.settings.tokens_per_day:
                raise RateLimited("Daily token limit reached", 3600, {"limit": ctx.settings.tokens_per_day})
        prior = await service.history(conn, conversation_id)
        await service.add_message(conn, conversation_id, "user", question)
        await service.set_title_if_empty(conn, conversation_id, question)

    plan = ChatPlan(
        user=user,
        conversation_id=conversation_id,
        scope=list(conversation.scope_document_ids),
        question=question,
        history=prior,
        started=started,
    )
    plan.prompt_template = str(await ctx.ops.config("prompt.chat"))
    plan.prompt_version = f"v{await ctx.ops.config_version('prompt.chat')}"
    plan.model_alias = (
        "fallback-chat"
        if await ctx.ops.config("llm.fallback_enabled")
        else str(await ctx.ops.config("model.chat"))
    )
    plan.top_k = int(await ctx.ops.config("rag.top_k"))
    embed_alias = str(await ctx.ops.config("model.embed"))
    plan.extra["embed_alias"] = embed_alias
    plan.key = cache_key(
        user_id=user.id,
        question=question,
        scope_document_ids=plan.scope,
        prompt_version=plan.prompt_version,
        model=plan.model_alias,
        retrieval={"top_k": plan.top_k, "embed": embed_alias},
    )
    return plan


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


async def stream_chat(ctx: QuillContext, plan: ChatPlan) -> AsyncIterator[str]:
    with tracer.start_as_current_span("chat") as span:
        span.set_attributes({"prompt_version": plan.prompt_version, "llm.alias": plan.model_alias})
        try:
            async for event in _stream_chat(ctx, plan, span):
                yield event
        except DomainError as exc:
            log.error("request_failed", exception_type=type(exc).__name__, message=exc.message[:200])
            yield sse("error", {"code": exc.code, "message": exc.message})
        except Exception as exc:
            log.error("request_failed", exception_type=type(exc).__name__, message=str(exc)[:200])
            yield sse("error", {"code": "internal_error", "message": "The answer could not be generated"})


async def _stream_chat(ctx: QuillContext, plan: ChatPlan, span: Any) -> AsyncIterator[str]:
    cached = await ctx.cache.get(plan.key)
    span.set_attribute("cache_hit", cached is not None)
    if cached is not None:
        content = str(cached["content"])
        ttft_ms = _elapsed_ms(plan.started)
        for i in range(0, len(content), CACHE_STREAM_STEP):
            yield sse("token", {"text": content[i : i + CACHE_STREAM_STEP]})
        latency_ms = _elapsed_ms(plan.started)
        async with ctx.engine.begin() as conn:
            message_id = await service.add_message(
                conn,
                plan.conversation_id,
                "assistant",
                content,
                citations=cached["citations"],
                prompt_version=plan.prompt_version,
                model=plan.model_alias,
                tokens_in=0,
                tokens_out=0,
                cost_usd=0,
                latency_ms=latency_ms,
                ttft_ms=ttft_ms,
                retrieval_top_score=cached.get("retrieval_top_score"),
                cache_hit=True,
            )
        METRICS.add("quill_answers", not_found=str(bool(cached.get("not_found"))).lower(), cache_hit="true")
        yield sse(
            "done",
            {
                "message_id": message_id,
                "citations": cached["citations"],
                "tokens_in": 0,
                "tokens_out": 0,
                "latency_ms": latency_ms,
                "ttft_ms": ttft_ms,
                "retrieval_top_score": cached.get("retrieval_top_score"),
                "cache_hit": True,
            },
        )
        return

    query = await ctx.llm.embed(str(plan.extra["embed_alias"]), [plan.question], input_type="query")
    debug = await ctx.ops.enabled("debug_logging")
    async with ctx.engine.begin() as conn:
        await user_scope(conn, plan.user.id)
        retrieval = await retrieve(conn, query.vectors[0], plan.question, plan.scope, plan.top_k, debug=debug)
    sources = retrieval.sources

    stats = StreamStats()
    if not sources:
        raw = NOT_FOUND_TEXT
        ttft_ms = _elapsed_ms(plan.started)
        yield sse("token", {"text": raw})
    else:
        messages = chat_messages(plan.prompt_template, sources, plan.question, plan.history)
        url_filter = StreamingUrlFilter(allowed_urls([s.text for s in sources]))
        parts: list[str] = []
        ttft_ms = None
        async for delta in ctx.llm.chat_stream(
            plan.model_alias,
            messages,
            stats,
            feature="chat",
            prompt_version=plan.prompt_version,
            max_tokens=700,
        ):
            parts.append(delta)
            safe = url_filter.feed(delta)
            if safe:
                if ttft_ms is None:
                    ttft_ms = _elapsed_ms(plan.started)
                yield sse("token", {"text": safe})
        tail = url_filter.flush()
        if tail:
            if ttft_ms is None:
                ttft_ms = _elapsed_ms(plan.started)
            yield sse("token", {"text": tail})
        raw = "".join(parts)
        if not raw.strip():  # e.g. a reasoning model that spent max_tokens thinking; never cache it
            raise UpstreamError("The model returned an empty answer. Please try again.")
        ttft_ms = ttft_ms if ttft_ms is not None else _elapsed_ms(plan.started)

    cited = citations(raw, sources)
    cited_texts = [s.text for s in sources if any(c["chunk_id"] == s.chunk_id for c in cited)]
    content, removed = filter_urls(raw, allowed_urls(cited_texts))
    if removed:
        log.warning("answer_url_removed", count=removed)
    not_found = is_not_found(content) or not sources
    latency_ms = _elapsed_ms(plan.started)
    METRICS.record("quill_llm_ttft", ttft_ms / 1000, model=plan.model_alias)
    METRICS.add("quill_answers", not_found=str(not_found).lower(), cache_hit="false")

    async with ctx.engine.begin() as conn:
        message_id = await service.add_message(
            conn,
            plan.conversation_id,
            "assistant",
            content,
            citations=cited,
            prompt_version=plan.prompt_version,
            model=plan.model_alias,
            tokens_in=stats.tokens_in,
            tokens_out=stats.tokens_out,
            cost_usd=round(stats.cost_usd, 6),
            latency_ms=latency_ms,
            ttft_ms=ttft_ms,
            retrieval_top_score=retrieval.top_score if sources else None,
            cache_hit=False,
        )
    await ctx.cache.put(
        plan.key,
        {
            "content": content,
            "citations": cited,
            "retrieval_top_score": retrieval.top_score if sources else None,
            "not_found": not_found,
        },
    )
    if sources and not not_found:
        schedule_groundedness(ctx, message_id, content, sources)
    yield sse(
        "done",
        {
            "message_id": message_id,
            "citations": cited,
            "tokens_in": stats.tokens_in,
            "tokens_out": stats.tokens_out,
            "latency_ms": latency_ms,
            "ttft_ms": ttft_ms,
            "retrieval_top_score": retrieval.top_score if sources else None,
            "cache_hit": False,
        },
    )


def schedule_groundedness(
    ctx: QuillContext, message_id: str, answer: str, sources: list[SourceChunk]
) -> None:
    from app.quill.groundedness import maybe_score

    task = asyncio.create_task(maybe_score(ctx, message_id, answer, sources))
    _background.add(task)
    task.add_done_callback(_background.discard)


async def stream_summary(ctx: QuillContext, user_id: str, document_id: str) -> AsyncIterator[str]:
    from sqlalchemy import text

    started = time.perf_counter()
    try:
        async with ctx.engine.begin() as conn:
            await user_scope(conn, user_id)
            doc = await service.get_document(conn, document_id)
            rows = (
                await conn.execute(
                    text("SELECT text, tokens FROM quill.chunks WHERE document_id = :id ORDER BY ord"),
                    {"id": document_id},
                )
            ).all()
        picked: list[str] = []
        budget = SUMMARY_CONTEXT_TOKENS
        for chunk_text, tokens in rows:
            if budget - int(tokens) < 0 and picked:
                break
            picked.append(str(chunk_text))
            budget -= int(tokens)
        if not picked:
            yield sse("error", {"code": "not_ready", "message": "The document has no indexed text yet"})
            return
        template = str(await ctx.ops.config("prompt.summarise"))
        version = f"v{await ctx.ops.config_version('prompt.summarise')}"
        alias = (
            "fallback-chat"
            if await ctx.ops.config("llm.fallback_enabled")
            else str(await ctx.ops.config("model.chat"))
        )
        stats = StreamStats()
        url_filter = StreamingUrlFilter(allowed_urls(picked))
        async for delta in ctx.llm.chat_stream(
            alias,
            summary_messages(template, doc.title, "\n\n".join(picked)),
            stats,
            feature="summary",
            prompt_version=version,
            max_tokens=600,
        ):
            safe = url_filter.feed(delta)
            if safe:
                yield sse("token", {"text": safe})
        tail = url_filter.flush()
        if tail:
            yield sse("token", {"text": tail})
        yield sse(
            "done",
            {
                "tokens_in": stats.tokens_in,
                "tokens_out": stats.tokens_out,
                "latency_ms": _elapsed_ms(started),
            },
        )
    except DomainError as exc:
        yield sse("error", {"code": exc.code, "message": exc.message})
    except Exception as exc:
        log.error("request_failed", exception_type=type(exc).__name__, message=str(exc)[:200])
        yield sse("error", {"code": "internal_error", "message": "The summary could not be generated"})
