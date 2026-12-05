"""Interfaces the agent graph depends on but does not own (wired in `app/wiring.py`)."""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, Field


class MemoryHit(BaseModel):
    """`{id, kind, title, text_excerpt, score, payload}` (spec section 8, in-process tools)."""

    id: str
    kind: str
    title: str
    text_excerpt: str
    score: float
    payload: dict[str, Any] = Field(default_factory=dict)


class KnowledgePort(Protocol):
    async def search_past_incidents(
        self, query: str, k: int = 4, *, exclude_family: str | None = None
    ) -> list[MemoryHit]: ...

    async def search_runbooks(self, query: str, k: int = 4) -> list[MemoryHit]: ...


class NotifierPort(Protocol):
    """Slack: the incident thread and the approval card."""

    async def incident_update(self, incident_id: str, text: str) -> None: ...

    async def approval_request(self, incident_id: str, proposal: dict[str, Any]) -> None: ...
