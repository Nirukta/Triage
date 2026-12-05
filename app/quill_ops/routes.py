"""quill-ops HTTP routes under `/quill/ops` (spec section 7). Every route needs a bearer token."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.common.auth.service_tokens import bearer
from app.quill_ops.interface import QuillOps


class ConfigPut(BaseModel):
    version: int | None = None
    value: Any = None
    actor: str | None = None


class FlagPost(BaseModel):
    enabled: bool
    actor: str | None = None


class CacheFlush(BaseModel):
    namespace: str


class DeployPost(BaseModel):
    sha: str
    actor: str = "ci"
    workflow_run_url: str | None = None


class SwitchPost(BaseModel):
    enabled: bool
    params: dict[str, Any] | None = None
    actor: str = "chaos"


def make_router(ops: QuillOps) -> APIRouter:
    router = APIRouter(prefix="/quill/ops", tags=["quill-ops"])

    @router.get("/config")
    async def get_config(request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        return await ops.config(bearer(request))

    @router.get("/config/history")
    async def config_history(request: Request, since: datetime | None = None) -> list[dict[str, Any]]:  # pyright: ignore[reportUnusedFunction]
        return await ops.config_history(bearer(request), since)

    @router.get("/events")
    async def events(  # pyright: ignore[reportUnusedFunction]
        request: Request, since: datetime | None = None, kind: str | None = None
    ) -> list[dict[str, Any]]:
        return await ops.events(bearer(request), since, kind)

    @router.get("/flags")
    async def flags(request: Request) -> list[dict[str, Any]]:  # pyright: ignore[reportUnusedFunction]
        return await ops.flags(bearer(request))

    @router.get("/deploys")
    async def deploys(request: Request, since: datetime | None = None) -> list[dict[str, Any]]:  # pyright: ignore[reportUnusedFunction]
        return await ops.deploys(bearer(request), since)

    @router.put("/config/{key}")
    async def put_config(key: str, body: ConfigPut, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        return await ops.set_config(
            bearer(request), key, actor=body.actor or "ops-api", version=body.version, value=body.value
        )

    @router.post("/flags/{name}")
    async def post_flag(name: str, body: FlagPost, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        flag = await ops.set_flag(bearer(request), name, enabled=body.enabled, actor=body.actor or "ops-api")
        return {"name": flag.name, "enabled": flag.enabled}

    @router.post("/cache/flush")
    async def flush(body: CacheFlush, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        return {"deleted": await ops.flush_cache(bearer(request), body.namespace, "ops-api")}

    @router.post("/deploys", status_code=204)
    async def post_deploy(body: DeployPost, request: Request) -> None:  # pyright: ignore[reportUnusedFunction]
        await ops.record_deploy(bearer(request), body.sha, body.actor, body.workflow_run_url)

    @router.post("/chaos/switch/{name}")
    async def switch(name: str, body: SwitchPost, request: Request) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        flag = await ops.set_switch(
            bearer(request), name, enabled=body.enabled, params=body.params, actor=body.actor
        )
        return {"name": flag.name, "enabled": flag.enabled}

    return router
