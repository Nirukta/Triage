"""Integration tests run against a real Postgres: `TEST_DATABASE_URL`, else `DATABASE_URL` from `.env`.

Testcontainers needs Docker, which the development laptop does not have, so the dev Supabase
database (already migrated) is used; every test deletes the rows it created.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.db import make_engine


def _database_url() -> str | None:
    if os.environ.get("TEST_DATABASE_URL"):
        return os.environ["TEST_DATABASE_URL"]
    env = Path(__file__).resolve().parents[2] / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("DATABASE_URL="):
                return line.split("=", 1)[1].strip().strip('"')
    return None


@pytest.fixture
def database_url() -> str:
    url = _database_url()
    if not url:
        pytest.skip("no TEST_DATABASE_URL or DATABASE_URL")
    return url


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    url = make_url(database_url).set(drivername="postgresql+asyncpg")
    eng = make_engine(url)
    yield eng
    await eng.dispose()


@pytest.fixture
def psycopg_url(database_url: str) -> str:
    return make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)
