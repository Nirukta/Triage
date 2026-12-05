"""LangGraph's Postgres checkpointer (spec section 9, "Checkpointing"): `thread_id = incident_id`.

Deserialisation is restricted to an allowlist of the graph's own models (LangGraph otherwise
accepts any importable type from checkpoint rows). The pool is small (the free Supabase pooler
allows few connections) and disables prepared statements, which poolers do not support.
"""

from __future__ import annotations

import asyncio
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.common.errors import ConfigError
from app.triage.agents import state as st
from app.triage.contracts import ActionName

ALLOWED_TYPES: tuple[type, ...] = (
    st.Evidence,
    st.Hypothesis,
    st.Task,
    st.HypothesisVerdict,
    st.EvidenceReport,
    st.ProposedAction,
    st.IncidentDecision,
    st.IncidentState,
    ActionName,
)


def serializer() -> JsonPlusSerializer:
    from app.triage.agents.graph import GraphState

    return JsonPlusSerializer(allowed_msgpack_modules=[*ALLOWED_TYPES, GraphState])


async def open_checkpointer(
    conninfo: str, *, max_size: int = 2
) -> tuple[AsyncPostgresSaver, AsyncConnectionPool[Any]]:
    if type(asyncio.get_running_loop()).__name__ == "ProactorEventLoop":
        raise ConfigError(
            "psycopg needs a selector event loop on Windows: run the app with `python -m app.serve`"
        )
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo,
        min_size=1,
        max_size=max_size,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
    )
    await pool.open()
    saver = AsyncPostgresSaver(pool, serde=serializer())  # pyright: ignore[reportArgumentType]
    await saver.setup()
    return saver, pool
