"""Alembic environment.

Two entry points:
- the app at startup passes an open connection in `config.attributes["connection"]`
  (see `app/common/migrate.py`, which holds the advisory lock);
- `alembic upgrade head` / `make migrate` builds an async engine from DATABASE_URL.
Migrations are plain SQL (`op.execute`), so there is no autogenerate target metadata.
"""

from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.common.db import database_url
from app.common.settings import DatabaseSettings

config = context.config


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_from_env() -> None:
    engine = create_async_engine(database_url(DatabaseSettings()), connect_args={"statement_cache_size": 0})
    async with engine.connect() as conn:
        await conn.run_sync(_run)
        await conn.commit()
    await engine.dispose()


if context.is_offline_mode():
    raise SystemExit("offline mode is not supported; run against a database")

existing = config.attributes.get("connection")
if existing is not None:
    _run(existing)
else:
    asyncio.run(_run_from_env())
