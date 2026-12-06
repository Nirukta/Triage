"""The answer cache (`quill.answer_cache`, replaces Redis on the free tier).

The key covers everything that changes an answer: the user, the normalised question, the
conversation's document scope, the prompt version, the chat model and the retrieval settings.
Scenario S15 deploys a build whose key leaves out the scope. Cache failures never fail a request:
they are logged as `cache_unavailable` and treated as a miss.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.logging import get_logger
from app.common.metrics import METRICS

log = get_logger(__name__)

TTL = timedelta(hours=6)
_SPACE = re.compile(r"\s+")


def normalise_question(question: str) -> str:
    return _SPACE.sub(" ", question.strip().lower()).rstrip("?!. ")


def cache_key(
    *,
    user_id: str,
    question: str,
    scope_document_ids: list[str],
    prompt_version: str,
    model: str,
    retrieval: dict[str, Any],
) -> str:
    material = {
        "u": user_id,
        "q": normalise_question(question),
        "scope": sorted(scope_document_ids),
        "p": prompt_version,
        "m": model,
        "r": retrieval,
    }
    return "answers:" + hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


class AnswerCache:
    def __init__(self, engine: AsyncEngine, ttl: timedelta = TTL) -> None:
        self._engine = engine
        self._ttl = ttl

    async def get(self, key: str) -> dict[str, Any] | None:
        try:
            async with self._engine.connect() as conn:
                value = await conn.scalar(
                    text("SELECT value FROM quill.answer_cache WHERE key = :k AND expires_at > now()"),
                    {"k": key},
                )
        except Exception as exc:
            log.warning("cache_unavailable", op="get", error_type=type(exc).__name__)
            METRICS.add("quill_cache_requests", result="miss")
            return None
        METRICS.add("quill_cache_requests", result="hit" if value is not None else "miss")
        if value is None:
            return None
        return json.loads(value) if isinstance(value, str) else dict(value)

    async def put(self, key: str, value: dict[str, Any]) -> None:
        try:
            async with self._engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO quill.answer_cache (key, value, expires_at) "
                        "VALUES (:k, CAST(:v AS JSONB), :exp) "
                        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, expires_at = EXCLUDED.expires_at"
                    ),
                    {"k": key, "v": json.dumps(value), "exp": datetime.now(UTC) + self._ttl},
                )
        except Exception as exc:
            log.warning("cache_unavailable", op="put", error_type=type(exc).__name__)

    async def purge_expired(self) -> int:
        async with self._engine.begin() as conn:
            result = await conn.execute(text("DELETE FROM quill.answer_cache WHERE expires_at <= now()"))
        return int(result.rowcount)  # type: ignore[attr-defined]
