"""The one FastAPI process (spec section 16).

Routes: `/api/*` Triage API, `/quill/api/*` Quill API, `/quill/ops/*` quill-ops; `/` serves the
Triage frontend and `/quill` the Quill frontend (static files with SPA fallback). Background
tasks (job runner, alert poller, detector, loadgen, Slack, ...) join the lifespan as they are
built.

Run locally: `uv run uvicorn app.main:app --reload --port 8000`.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.db import database_url, make_engine
from app.common.errors import NotFound, install_error_handlers
from app.common.logging import configure_logging, get_logger
from app.common.settings import DatabaseSettings, ServiceSettings

log = get_logger(__name__)

# In the image the frontends are copied to /app/static/{quill,triage} (Dockerfile).
DEFAULT_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
DB_CHECK_TIMEOUT_S = 3.0
# Paths that belong to an API: never answered with a frontend's index.html.
API_PREFIXES = ("api/", "quill/api/", "quill/ops/")


def process_memory_mb() -> float | None:
    """Resident memory of this process in MB (Linux /proc; None where unavailable)."""
    try:
        status = Path("/proc/self/status").read_text(encoding="ascii")
    except OSError:
        return None
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            return round(int(line.split()[1]) / 1024, 1)
    return None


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
    router = APIRouter()

    @router.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        """Liveness (Render health check, UptimeRobot). Always 200 while the process serves."""
        settings: ServiceSettings = request.app.state.settings
        return {
            "status": "ok",
            "deploy_sha": settings.deploy_sha,
            "memory_mb": process_memory_mb(),
            "db": await check_database(request.app.state.engine),
        }

    @router.get("/api/ready")
    async def ready(request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Readiness: 503 unless the database answers."""
        db = await check_database(request.app.state.engine)
        return JSONResponse(
            {"status": "ok" if db == "ok" else "unavailable", "db": db},
            status_code=200 if db == "ok" else 503,
        )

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
            return FileResponse(candidate)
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


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: ServiceSettings = app.state.settings
    configure_logging("triage", settings.deploy_sha)
    db_settings = DatabaseSettings()
    engine = make_engine(database_url(db_settings)) if db_settings.database_url else None
    app.state.engine = engine
    log.info("app.start", env=settings.env, deploy_sha=settings.deploy_sha, db=engine is not None)
    try:
        yield
    finally:
        if engine is not None:
            await engine.dispose()
        log.info("app.stop")


def create_app(settings: ServiceSettings | None = None, static_dir: Path | None = None) -> FastAPI:
    app = FastAPI(
        title="Triage",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.settings = settings or ServiceSettings()
    app.state.engine = None
    install_error_handlers(app)
    app.include_router(_health_router())
    # Feature routers (/api/..., /quill/api/..., /quill/ops/...) are included here, before the
    # frontend catch-all.
    app.include_router(_frontend_router(static_dir or Path(os.environ.get("STATIC_DIR", DEFAULT_STATIC_DIR))))
    return app


app = create_app()
