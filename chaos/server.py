"""`chaos serve`: the runner the Triage chaos panel calls through `CHAOS_RUNNER_URL`.

`POST /inject {scenario, variant}` and `POST /reset` start work in the background and return at
once (deploy scenarios take minutes); `GET /status` reports what is running. Every request needs
`Authorization: Bearer $CHAOS_RUNNER_TOKEN`. Status never includes manifest contents, so nothing
the agents could read reveals the ground truth.
"""

from __future__ import annotations

import asyncio
import hmac
from collections import deque
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from chaos import manifests, runner
from chaos.context import ChaosContext
from chaos.models import Variant
from chaos.reset import reset


class InjectIn(BaseModel):
    scenario: str = Field(pattern=r"^S\d{2}$")
    variant: Variant = "clean"


class State:
    def __init__(self) -> None:
        self.task: asyncio.Task[Any] | None = None
        self.action: str | None = None
        self.started_at: datetime | None = None
        self.error: str | None = None
        self.log: deque[str] = deque(maxlen=50)

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()


def make_app(ctx: ChaosContext, token: str) -> FastAPI:
    app = FastAPI(title="chaos runner", docs_url=None, redoc_url=None, openapi_url=None)
    state = State()

    def auth(authorization: str | None) -> None:
        given = (authorization or "").removeprefix("Bearer ").strip()
        if not given or not hmac.compare_digest(given, token):
            raise HTTPException(status_code=401, detail="bad or missing runner token")

    def start(action: str, work: Any) -> dict[str, Any]:
        if state.busy:
            raise HTTPException(status_code=409, detail=f"busy: {state.action}")
        state.action, state.started_at, state.error = action, datetime.now(UTC), None
        state.log.clear()

        async def wrapped() -> None:
            try:
                await work
            except Exception as exc:  # reported through /status
                state.error = f"{type(exc).__name__}: {exc}"[:300]

        state.task = asyncio.create_task(wrapped())
        return {"accepted": True, "action": action}

    @app.post("/inject", status_code=202)
    async def inject(body: InjectIn, authorization: str | None = Header(default=None)) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        auth(authorization)
        return start(
            f"inject {body.scenario} ({body.variant})",
            runner.inject(ctx, body.scenario, body.variant, say=state.log.append),
        )

    @app.post("/reset", status_code=202)
    async def do_reset(authorization: str | None = Header(default=None)) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        auth(authorization)
        return start("reset", reset(ctx, say=state.log.append))

    @app.get("/status")
    async def status(authorization: str | None = Header(default=None)) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        auth(authorization)
        active = manifests.active_runs(ctx.settings.chaos_manifest_dir)
        return {
            "active": [r.split("-", 1)[1] for r in active],  # "S09-clean", never the manifest
            "running": state.action if state.busy else None,
            "started_at": state.started_at.isoformat() if state.started_at else None,
            "error": state.error,
            "log": list(state.log),
        }

    return app
