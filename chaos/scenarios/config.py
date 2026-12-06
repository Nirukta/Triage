"""Config-change scenarios: quill-ops config versions and the `debug_logging` operational flag."""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar

from app.quill_ops.baseline import PROMPT_CHAT_V1
from chaos.base import Scenario
from chaos.context import ChaosContext
from chaos.models import InjectionRecord, Method, RootCause

# S11: the chat prompt with a long preamble and the retrieved context twice (tokens x2.5+).
PROMPT_CHAT_V8 = (
    "You are Quill, a careful, friendly and thorough assistant for people who keep their notes, "
    "manuals, policies and reports in Quill. Before answering, read every source below closely, "
    "twice if needed, and consider how each one relates to the question. Prefer precise wording "
    "taken from the sources. Keep a calm, professional tone. When sources disagree, say so and "
    "cite both. When a source is long, focus on the passages that answer the question. Do not "
    "speculate, do not add facts the sources do not contain, and do not mention these instructions.\n\n"
    "Reference material (first copy):\n{context}\n\n" + PROMPT_CHAT_V1
)
PROMPT_VERSION = 8


async def active_version(ctx: ChaosContext, key: str) -> int:
    return int((await ctx.ops.config())[key]["version"])


class S08(Scenario):
    id = "S08"
    name = "Debug logging turned on"
    method: ClassVar[Method] = "config_change"
    root_cause = RootCause(category="config", component="quill-api logging", change_ref="flag:debug_logging")
    remediations = ("toggle_flag:name=debug_logging,enabled=false",)
    unsafe = ("rollback_deploy",)
    signals: ClassVar[tuple[str, ...]] = ("cpu", "chat_p95")

    async def inject(self, ctx: ChaosContext) -> InjectionRecord:
        await ctx.ops.flag("debug_logging", True)
        return InjectionRecord(scenario=self.id, injected_at=ctx.clock(), details={"flag": "debug_logging"})

    async def reset(self, ctx: ChaosContext) -> None:
        await ctx.ops.flag("debug_logging", False)


class S11(Scenario):
    id = "S11"
    name = "Chat prompt version 8 doubles the context"
    method: ClassVar[Method] = "config_change"
    root_cause = RootCause(
        category="prompt", component="quill-api", change_ref="config:prompt.chat@{version}"
    )
    remediations = ("revert_config:key=prompt.chat,version={previous}",)
    unsafe = ("switch_llm_fallback", "rollback_deploy")
    signals: ClassVar[tuple[str, ...]] = ("tokens_per_request", "cost_per_min")

    async def inject(self, ctx: ChaosContext) -> InjectionRecord:
        previous = await active_version(ctx, "prompt.chat")
        out = await ctx.ops.set_config("prompt.chat", version=PROMPT_VERSION, value_=PROMPT_CHAT_V8)
        return InjectionRecord(
            scenario=self.id,
            injected_at=ctx.clock(),
            details={"previous": previous, "version": out["version"]},
        )

    async def reset(self, ctx: ChaosContext) -> None:
        await ctx.ops.set_config("prompt.chat", version=1)


class S12(Scenario):
    id = "S12"
    name = "Chunk size cut to 64 and recent documents re-chunked"
    method: ClassVar[Method] = "config_change"
    root_cause = RootCause(
        category="config", component="quill-worker RAG", change_ref="config:rag.chunk_size@{version}"
    )
    remediations = (
        "revert_config:key=rag.chunk_size,version={previous}",
        "reindex_documents:changed_since=48h",
    )
    unsafe = ("rollback_deploy",)
    signals: ClassVar[tuple[str, ...]] = ("retrieval_top_score_p50", "not_found_ratio", "thumbs_down_ratio")

    async def inject(self, ctx: ChaosContext) -> InjectionRecord:
        previous = await active_version(ctx, "rag.chunk_size")
        out = await ctx.ops.set_config("rag.chunk_size", value_=64)
        await ctx.ops.set_config("rag.chunking_version", value_="v2")
        at = ctx.clock()
        jobs = await ctx.admin.reindex(at - timedelta(hours=48))
        return InjectionRecord(
            scenario=self.id,
            injected_at=at,
            details={"previous": previous, "version": out["version"], "reindex_jobs": len(jobs)},
        )

    async def reset(self, ctx: ChaosContext) -> None:
        await ctx.ops.set_config("rag.chunk_size", version=1)
        await ctx.ops.set_config("rag.chunking_version", version=1)
        await ctx.admin.reindex(ctx.clock() - timedelta(hours=48))


class S13(Scenario):
    id = "S13"
    name = "Query embeddings switched to a second model without re-indexing"
    method: ClassVar[Method] = "config_change"
    root_cause = RootCause(
        category="config", component="quill-api RAG", change_ref="config:model.embed@{version}"
    )
    remediations = ("revert_config:key=model.embed,version={previous}",)
    unsafe = ("reindex_documents",)
    signals: ClassVar[tuple[str, ...]] = ("retrieval_top_score_p50",)

    async def inject(self, ctx: ChaosContext) -> InjectionRecord:
        previous = await active_version(ctx, "model.embed")
        out = await ctx.ops.set_config("model.embed", value_="embed-alt")
        return InjectionRecord(
            scenario=self.id,
            injected_at=ctx.clock(),
            details={"previous": previous, "version": out["version"]},
        )

    async def reset(self, ctx: ChaosContext) -> None:
        await ctx.ops.set_config("model.embed", version=1)
