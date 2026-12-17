"""The one FastAPI process (spec section 16).

Routes: `/api/*` Triage API, `/quill/api/*` Quill API, `/quill/ops/*` quill-ops; `/` serves the
Triage frontend and `/quill` the Quill frontend (static files with SPA fallback).

Startup (lifespan): logging and telemetry; Alembic `upgrade head` under an advisory lock; config
baseline seeding; the boot record (`ops_events`, deploy annotation, `app_starts_total`); then the
background tasks, each under its own advisory lock. Shutdown (SIGTERM): stop taking jobs, let
running work checkpoint, record the stop, flush telemetry.

Run locally: `uv run uvicorn app.main:app --reload --port 8000`.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common import process, telemetry
from app.common.db import database_url
from app.common.errors import NotFound, install_error_handlers
from app.common.http_metrics import http_metrics_middleware
from app.common.jobs import QUILL_QUEUE, TRIAGE_QUEUE, Job
from app.common.logging import configure_logging, get_logger
from app.common.metrics import METRICS
from app.common.migrate import upgrade_head
from app.common.runner import JobRunner
from app.common.settings import DatabaseSettings, ServiceSettings
from app.common.tasks import TaskSpec, TaskSupervisor
from app.quill import ingest
from app.quill import routes as quill_routes
from app.quill.faults import api_fault_middleware, install_db_delay
from app.quill.sampler import probe_fallback, run_sampler
from app.quill_ops import routes as ops_routes
from app.quill_ops.boot import current_environment, settings_snapshot
from app.wiring import Services, build_services

log = get_logger(__name__)

# In the image the frontends are copied to /app/static/{quill,triage} (Dockerfile).
DEFAULT_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
DB_CHECK_TIMEOUT_S = 3.0
# Paths that belong to an API: never answered with a frontend's index.html.
API_PREFIXES = ("api/", "quill/api/", "quill/ops/")


def process_memory_mb() -> float | None:
    return process.memory_mb()


async def check_database(engine: AsyncEngine | None) -> str:
    """'ok', 'error' or 'not_configured'. Never raises."""
    if engine is None:
        return "not_configured"
    try:
        async with asyncio.timeout(DB_CHECK_TIMEOUT_S), engine.connect() as conn:
            await conn.execute(text("select 1"))
    except Exception as exc:
        log.warning("health.db_check_failed", error_type=type(exc).__name__)
        return "error"
    return "ok"


def _health_router() -> APIRouter:
    router = APIRouter(tags=["health"])

    async def health(request: Request) -> dict[str, Any]:
        """Liveness (Render health check, UptimeRobot). Always 200 while the process serves."""
        settings: ServiceSettings = request.app.state.settings
        return {
            "status": "ok",
            "deploy_sha": settings.deploy_sha,
            "memory_mb": process_memory_mb(),
            "db": await check_database(request.app.state.engine),
        }

    async def ready(request: Request) -> JSONResponse:
        """Readiness: 503 unless the database answers."""
        db = await check_database(request.app.state.engine)
        return JSONResponse(
            {"status": "ok" if db == "ok" else "unavailable", "db": db},
            status_code=200 if db == "ok" else 503,
        )

    for prefix in ("/api", "/quill/api"):
        router.add_api_route(f"{prefix}/health", health, methods=["GET"])
        router.add_api_route(f"{prefix}/ready", ready, methods=["GET"])
    return router


def _placeholder(name: str, deploy_sha: str) -> HTMLResponse:
    """Shown when the frontend is not built (local backend-only runs)."""
    return HTMLResponse(
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{name}</title></head>"
        f"<body><h1>{name}</h1><p>Frontend not built. Run <code>pnpm dev</code>, or "
        f"<code>pnpm build</code> and copy <code>web/*/dist</code> to <code>static/</code>.</p>"
        f"<p>deploy {deploy_sha[:12]}</p></body></html>"
    )


def _spa_response(app_dir: Path, rel: str, name: str, deploy_sha: str) -> Response:
    """A file under `app_dir` if it exists, else the SPA's index.html, else a placeholder."""
    if rel:
        candidate = (app_dir / rel).resolve()
        if candidate.is_relative_to(app_dir.resolve()) and candidate.is_file():
            cache = "public, max-age=31536000, immutable" if "/assets/" in f"/{rel}" else "no-cache"
            return FileResponse(candidate, headers={"Cache-Control": cache})
    index = app_dir / "index.html"
    if index.is_file():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return _placeholder(name, deploy_sha)


def _frontend_router(static_dir: Path) -> APIRouter:
    router = APIRouter()

    @router.get("/{path:path}", include_in_schema=False)
    async def frontend(path: str, request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        if path.startswith(API_PREFIXES) or path in ("api", "quill/api", "quill/ops"):
            raise NotFound("No such route", {"path": f"/{path}"})
        sha: str = request.app.state.settings.deploy_sha
        if path == "quill" or path.startswith("quill/"):
            return _spa_response(static_dir / "quill", path.removeprefix("quill").lstrip("/"), "Quill", sha)
        return _spa_response(static_dir / "triage", path, "Triage", sha)

    return router


# ---------------------------------------------------------------- startup


def job_handlers(services: Services) -> dict[str, Callable[[Job], Awaitable[None]]]:
    handlers: dict[str, Callable[[Job], Awaitable[None]]] = {
        ingest.INGEST: partial(ingest.handle_ingest, services.quill),
    }
    handlers.update(services.extra.get("job_handlers", {}))
    return handlers


def task_specs(services: Services) -> list[TaskSpec]:
    runner = JobRunner(
        services.jobs,
        job_handlers(services),
        [TRIAGE_QUEUE, QUILL_QUEUE],
        stall_check=partial(services.ops.enabled, "fault_runner_stall"),
    )
    specs = [
        TaskSpec("job_runner", runner.run),
        TaskSpec(
            "ops_sampler",
            partial(
                run_sampler,
                engine=services.engine,
                ops=services.ops,
                cache=services.quill.cache,
                service=services.service,
                llm=services.llm_settings,
            ),
        ),
    ]
    specs.extend(services.extra.get("tasks", []))
    return specs


def log_canary(settings: ServiceSettings) -> bool:
    """Spec section 17, canary test: in tests only, log CANARY_SECRET once in a deliberately unsafe line.

    The value sits in a field the log redactor does not treat as secret, so it reaches the log
    pipeline (Loki) and the redaction downstream (MCP tools, steps, postmortems) has to catch it.
    """
    canary = os.environ.get("CANARY_SECRET")
    if settings.env != "test" or not canary:
        return False
    log.warning("canary_debug_line", detail=f"unsafe debug value {canary}")
    return True


async def startup(app: FastAPI, services: Services) -> TaskSupervisor | None:
    settings = services.service
    log_canary(settings)
    alembic_head: str | None = None
    if os.environ.get("SKIP_MIGRATIONS") != "1":
        alembic_head = await upgrade_head(
            database_url(DatabaseSettings()).set(drivername="postgresql+asyncpg")
        )
        log.info("migrations_applied", head=alembic_head)
    await services.ops.seed_baseline()
    await services.ops.refresh()
    for hook in services.extra.get("startup_hooks", []):
        await hook()
    boot = await services.ops.record_boot(
        settings.deploy_sha,
        alembic_head,
        settings=settings_snapshot(current_environment()),
        instance=os.environ.get("RENDER_INSTANCE_ID"),
    )
    METRICS.add("app_starts")
    fallback_up = await probe_fallback(services.llm_settings)
    METRICS.set("dependency_up", 1 if fallback_up else 0, name="fallback")
    if not fallback_up:
        log.warning(
            "dependency_unreachable", name="fallback", base_url=services.llm_settings.fallback_base_url
        )
    log.info(
        "startup",
        env=settings.env,
        deploy_sha=settings.deploy_sha,
        previous_sha=boot.get("previous_sha"),
        reason=boot.get("reason"),
        demo_mode=settings.demo_mode,
        config={k: v["version"] for k, v in (await services.ops.active_config()).items()},
    )
    supervisor = TaskSupervisor(database_url(DatabaseSettings()), task_specs(services))
    supervisor.start()
    return supervisor


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: ServiceSettings = app.state.settings
    configure_logging("triage", settings.deploy_sha)
    services: Services | None = app.state.services
    if telemetry.setup("triage", settings):
        telemetry.instrument_app(app, services.engine if services else None)
    supervisor: TaskSupervisor | None = None
    if services is not None and services.db_configured:
        app.state.engine = services.engine
        try:
            supervisor = await startup(app, services)
        except Exception as exc:
            # Serve health and static pages anyway, so Render shows the error in the logs and the
            # previous deploy stays rollback-able. No scenario may crash the app on startup.
            log.error("startup_failed", error_type=type(exc).__name__, error=str(exc)[:500])
    try:
        yield
    finally:
        if supervisor is not None:
            await supervisor.stop()
        if services is not None and services.db_configured:
            try:
                await services.ops.record_service_event("stop", settings.deploy_sha, "shutdown")
            except Exception as exc:
                log.warning("shutdown_record_failed", error_type=type(exc).__name__)
            pool = services.extra.get("checkpoint_pool")
            if pool is not None:
                await pool.close()
            await services.engine.dispose()
        log.info("app.stop")
        telemetry.shutdown()


def create_app(
    settings: ServiceSettings | None = None,
    static_dir: Path | None = None,
    *,
    services: Services | None = None,
    wire: bool = True,
) -> FastAPI:
    settings = settings or ServiceSettings()
    app = FastAPI(
        title="Triage",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.engine = None
    if services is None and wire:
        services = build_services(settings)
    app.state.services = services
    install_error_handlers(app)
    app.include_router(_health_router())
    if services is not None:
        install_db_delay(services.engine, services.ops)
        app.middleware("http")(api_fault_middleware(services.ops))
        app.include_router(ops_routes.make_router(services.quill_ops))
        app.include_router(quill_routes.make_router(services.quill, services.tokens))
        for router in services.extra.get("routers", []):
            app.include_router(router)
    app.middleware("http")(http_metrics_middleware)
    # Outermost: compress JSON and the frontend bundles. Starlette never compresses
    # text/event-stream, so SSE streams still flush event by event.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.include_router(_frontend_router(static_dir or Path(os.environ.get("STATIC_DIR", DEFAULT_STATIC_DIR))))
    return app


app = create_app()
