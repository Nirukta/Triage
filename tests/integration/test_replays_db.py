"""Replay seeds against a real database: load, skip, replace, export, clean up."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.db import system_scope
from app.replays import DELETE_ORDER, export_incident, load_seeds
from tests.test_replays import make_seed

pytestmark = pytest.mark.integration


async def test_round_trip_against_the_database(engine: AsyncEngine) -> None:
    seed = make_seed()
    iid = seed["incident"]["id"]
    try:
        assert await load_seeds(engine, {"a.json": seed}, replace=False) == {"a.json": "loaded"}
        assert await load_seeds(engine, {"a.json": seed}, replace=False) == {"a.json": "skipped"}
        assert await load_seeds(engine, {"a.json": seed}, replace=True) == {"a.json": "replaced"}
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT human_id, is_replay_seed FROM triage.incidents WHERE id = :i"), {"i": iid}
                )
            ).one()
        assert row[0].startswith("R-") and row[1] is True

        out = await export_incident(engine, iid)
        assert [s["step_type"] for s in out["agent_steps"]] == ["status", "approval"]
        assert out["approvals"][0]["proposal_hash"] == "ab" * 32
        assert out["incident"]["cost_usd"] == pytest.approx(0.0123)
        assert out["postmortems"][0]["markdown"] == "# Postmortem"
    finally:
        async with engine.begin() as conn:
            await system_scope(conn)
            for sql in DELETE_ORDER:
                await conn.execute(text(sql), {"i": iid})
