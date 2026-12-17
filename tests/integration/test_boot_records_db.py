"""Boot records in the real database: settings changes and the reason for each start."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.ids import new_id
from app.quill_ops.store import OpsStore

pytestmark = pytest.mark.integration


@pytest.fixture
async def actor(engine: AsyncEngine) -> AsyncIterator[str]:
    name = f"boot-test-{new_id()[-8:]}"
    yield name
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "DELETE FROM quill.ops_events WHERE new_value->>'boot_id' IN "
                "(SELECT new_value->>'boot_id' FROM quill.ops_events WHERE actor = :a AND kind = 'service')"
            ),
            {"a": name},
        )
        await conn.execute(text("DELETE FROM quill.ops_events WHERE actor = :a"), {"a": name})


async def test_boot_records_explain_each_start(engine: AsyncEngine, actor: str) -> None:
    since = datetime.now(UTC) - timedelta(minutes=5)
    sha = f"test-{actor}"
    first = OpsStore(engine)
    await first.record_boot(sha, "0001", actor, settings={"LLM_MODEL_STRONG": "m1"}, instance="i1")
    # The database may hold real starts, so the first record can differ from them in many settings.
    earlier = {e["id"] for e in await first.events(since, "config")}

    second = OpsStore(engine)
    saved = await second.record_boot(sha, "0001", actor, settings={"LLM_MODEL_STRONG": "m2"}, instance="i2")
    assert saved["reason"] == "settings were changed on the host (LLM_MODEL_STRONG)"
    changes = [
        e for e in await second.events(since, "config") if e["actor"] == actor and e["id"] not in earlier
    ]
    assert [(c["subject"], c["old_value"], c["new_value"]) for c in changes] == [
        ("env:LLM_MODEL_STRONG", {"value": "m1"}, {"value": "m2"})
    ]

    third = OpsStore(engine)
    crashed = await third.record_boot(sha, "0001", actor, settings={"LLM_MODEL_STRONG": "m2"}, instance="i2")
    assert "crashed or was killed" in crashed["reason"]

    await third.record_service_event("stop", sha, "shutdown")
    clean = await OpsStore(engine).record_boot(
        sha, "0001", actor, settings={"LLM_MODEL_STRONG": "m2"}, instance="i2"
    )
    assert "clean stop" in clean["reason"]
    deploys = [d for d in await third.deploys(since) if d["sha"] == sha]
    assert len(deploys) == 1  # only the first start changed the version
