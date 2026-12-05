"""Run Alembic migrations under a Postgres advisory lock (spec section 16).

The app runs `upgrade head` at startup. During a deploy the old and new processes overlap, so
only the holder of the lock migrates; the other waits, then sees the head already applied.
The executor's `rollback_deploy` uses `downgrade_to` before asking Render to roll back (S02).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

MIGRATION_LOCK_KEY = 7_301_001
MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def alembic_config() -> Config:
    """Built in code so the image needs no alembic.ini."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    return cfg


def code_head() -> str | None:
    """The newest revision in this build's migrations folder."""
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def _current(conn: Connection) -> str | None:
    return MigrationContext.configure(conn).get_current_revision()


def _upgrade(conn: Connection, target: str) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = conn
    command.upgrade(cfg, target)


def _downgrade(conn: Connection, target: str) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = conn
    command.downgrade(cfg, target)


async def _locked(url: URL, fn_name: str, target: str) -> str | None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": MIGRATION_LOCK_KEY})
            await conn.commit()
            try:
                if fn_name == "upgrade":
                    await conn.run_sync(_upgrade, target)
                else:
                    await conn.run_sync(_downgrade, target)
                await conn.commit()
                return await conn.run_sync(_current)
            finally:
                await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MIGRATION_LOCK_KEY})
                await conn.commit()
    finally:
        await engine.dispose()


async def upgrade_head(url: URL) -> str | None:
    """Apply every pending migration; returns the database's revision afterwards."""
    return await _locked(url, "upgrade", "head")


async def downgrade_to(url: URL, revision: str) -> str | None:
    """Downgrade to `revision` (the target deploy's head) before a rollback."""
    return await _locked(url, "downgrade", revision)


async def current_revision(url: URL) -> str | None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(_current)
    finally:
        await engine.dispose()


def _cli() -> None:
    """`python -m app.common.migrate [upgrade|current|downgrade REVISION]` (make migrate)."""
    import argparse

    from app.common.db import database_url
    from app.common.settings import DatabaseSettings

    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="?", default="upgrade", choices=["upgrade", "current", "downgrade"])
    parser.add_argument("revision", nargs="?")
    args = parser.parse_args()
    url = database_url(DatabaseSettings())
    if args.command == "upgrade":
        print("database at", asyncio.run(upgrade_head(url)))
    elif args.command == "current":
        print("database at", asyncio.run(current_revision(url)), "; code head", code_head())
    else:
        if not args.revision:
            parser.error("downgrade needs a revision")
        print("database at", asyncio.run(downgrade_to(url, args.revision)))


if __name__ == "__main__":
    _cli()
