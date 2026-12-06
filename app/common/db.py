"""Async SQLAlchemy engine and session helpers (one Supabase database, spec section 16).

The app connects with the Supabase login from DATABASE_URL and immediately switches to the
`app_runtime` role (created by the baseline migration), so row-level security on Quill's
documents and chunks applies and `audit_log` is append-only (SEC-10, SEC-15). Migrations use a
separate owner connection (`app/common/migrate.py`).

Every Quill request sets `app.user_id` for its transaction with `user_scope`; trusted background
work (ingestion jobs, admin endpoints, retrieval for evaluation) uses `system_scope`.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import URL, event, make_url, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app.common.errors import ConfigError
from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.common.settings import DatabaseSettings

log = get_logger(__name__)

POOL_SIZE = 10
MAX_OVERFLOW = 5
APP_ROLE = "app_runtime"
SLOW_QUERY_S = 0.5  # `slow_query` log events; the Data stores dashboard counts them in Loki


def database_url(settings: DatabaseSettings) -> URL:
    """DATABASE_URL (as Supabase prints it, `postgresql://...`) with the asyncpg driver."""
    if settings.database_url is None:
        raise ConfigError("DATABASE_URL is not set", {"env": "DATABASE_URL"})
    url = make_url(settings.database_url.get_secret_value())
    if url.get_backend_name() != "postgresql":
        raise ConfigError("DATABASE_URL must be a postgresql:// connection string")
    return url.set(drivername="postgresql+asyncpg")


def psycopg_conninfo(settings: DatabaseSettings) -> str:
    """The same database as a libpq string, for LangGraph's psycopg checkpointer."""
    url = database_url(settings).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


class TimedPool(AsyncAdaptedQueuePool):
    """Records how long a caller waited for a connection (`quill_db_pool_wait_seconds`) and logs
    `db_pool_timeout` when the wait times out (scenario S03 shrinks the pool)."""

    def _do_get(self) -> Any:  # pyright: ignore[reportIncompatibleMethodOverride]
        started = time.perf_counter()
        try:
            return super()._do_get()
        except PoolTimeoutError:
            log.error("db_pool_timeout", pool_size=self.size(), overflow=self.overflow())
            raise
        finally:
            METRICS.record("quill_db_pool_wait", time.perf_counter() - started, service="quill-api")


def pool_stats(engine: AsyncEngine) -> tuple[int, int]:
    """(connections in use, overflow connections in use)."""
    pool: Any = engine.sync_engine.pool
    try:
        return int(pool.checkedout()), max(0, int(pool.overflow()))
    except AttributeError:
        return 0, 0


def make_engine(
    url: URL,
    pool_size: int = POOL_SIZE,
    max_overflow: int = MAX_OVERFLOW,
    app_role: bool = True,
    **kwargs: Any,
) -> AsyncEngine:
    kwargs.setdefault("poolclass", TimedPool)
    engine = create_async_engine(
        url, pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True, pool_timeout=10, **kwargs
    )
    _log_slow_queries(engine)
    if app_role:

        @event.listens_for(engine.sync_engine, "connect")
        def _set_role(dbapi_connection: Any, _record: Any) -> None:  # pyright: ignore[reportUnusedFunction]
            cursor = dbapi_connection.cursor()
            cursor.execute(f"SET ROLE {APP_ROLE}")
            cursor.close()

    return engine


def statement_kind(statement: str) -> str:
    """The SQL verb and first table-ish word, e.g. `SELECT quill.chunks` (never parameters)."""
    words = statement.split()
    verb = words[0].upper() if words else "?"
    target = next(
        (words[i + 1] for i, w in enumerate(words[:-1]) if w.upper() in ("FROM", "INTO", "UPDATE")), ""
    )
    return f"{verb} {target}".strip()[:80]


def _log_slow_queries(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _start(  # pyright: ignore[reportUnusedFunction]
        conn: Any, _cursor: Any, _statement: str, _params: Any, _context: Any, _many: bool
    ) -> None:
        conn.info.setdefault("query_started", []).append(time.perf_counter())

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def _end(  # pyright: ignore[reportUnusedFunction]
        conn: Any, _cursor: Any, statement: str, _params: Any, _context: Any, _many: bool
    ) -> None:
        started: list[float] = conn.info.get("query_started") or []
        if not started:
            return
        elapsed = time.perf_counter() - started.pop()
        if elapsed >= SLOW_QUERY_S:
            log.warning("slow_query", duration_ms=round(elapsed * 1000), statement=statement_kind(statement))


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def user_scope(conn: AsyncConnection, user_id: str) -> None:
    """Row-level security context for one Quill user, for the current transaction only."""
    await conn.execute(text("SELECT set_config('app.user_id', :uid, true)"), {"uid": user_id})


async def system_scope(conn: AsyncConnection) -> None:
    """Trusted background context (ingestion, admin, evaluation), current transaction only."""
    await conn.execute(text("SELECT set_config('app.system', 'on', true)"))
