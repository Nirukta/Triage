"""Async SQLAlchemy engine and session helpers (one Supabase database, spec section 16)."""

from __future__ import annotations

from sqlalchemy import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.common.errors import ConfigError
from app.common.settings import DatabaseSettings

POOL_SIZE = 10
MAX_OVERFLOW = 5


def database_url(settings: DatabaseSettings) -> URL:
    """DATABASE_URL (as Supabase prints it, `postgresql://...`) with the asyncpg driver."""
    if settings.database_url is None:
        raise ConfigError("DATABASE_URL is not set", {"env": "DATABASE_URL"})
    url = make_url(settings.database_url.get_secret_value())
    if url.get_backend_name() != "postgresql":
        raise ConfigError("DATABASE_URL must be a postgresql:// connection string")
    return url.set(drivername="postgresql+asyncpg")


def make_engine(url: URL, pool_size: int = POOL_SIZE, max_overflow: int = MAX_OVERFLOW) -> AsyncEngine:
    return create_async_engine(url, pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
