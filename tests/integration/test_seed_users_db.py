"""Seeding the Triage admin against a real database matches an existing login without regard to case."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.ids import new_id
from app.seed import seed_triage_users

pytestmark = pytest.mark.integration

LOGIN = "Seed-Case-Test"


async def _rows(engine: AsyncEngine) -> list[tuple[str, str]]:
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT github_login, role FROM triage.users WHERE lower(github_login) = lower(:l)"),
            {"l": LOGIN},
        )
        return [(r[0], r[1]) for r in result]


async def test_existing_sign_in_is_promoted_not_duplicated(engine: AsyncEngine) -> None:
    try:
        # The user signed in first: stored as GitHub spells the login, role viewer.
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO triage.users (id, github_login, role) VALUES (:id, :l, 'viewer')"),
                {"id": new_id(), "l": LOGIN},
            )
        await seed_triage_users(engine, f"  {LOGIN.lower()} ")
        assert await _rows(engine) == [(LOGIN, "admin")]
        await seed_triage_users(engine, LOGIN.upper())  # repeating it changes nothing
        assert await _rows(engine) == [(LOGIN, "admin")]
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM triage.users WHERE lower(github_login) = lower(:l)"), {"l": LOGIN}
            )
