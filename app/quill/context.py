"""Everything a Quill request or job needs, built once in `app/main.py`."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.auth.sessions import SessionCodec
from app.common.jobs import JobQueue
from app.common.llm import LLMClient
from app.common.settings import ServiceSettings
from app.quill.rag.cache import AnswerCache
from app.quill.settings import QuillSettings
from app.quill_ops.store import OpsStore


@dataclass
class QuillContext:
    engine: AsyncEngine
    llm: LLMClient
    ops: OpsStore
    cache: AnswerCache
    jobs: JobQueue
    codec: SessionCodec
    settings: QuillSettings
    service: ServiceSettings
