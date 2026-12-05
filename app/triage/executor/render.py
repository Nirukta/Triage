# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""Render API client used only by the executor: rollback and restart (spec section 18, "Render API")."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.common.logging import get_logger

log = get_logger(__name__)

API = "https://api.render.com/v1"
LIVE = "live"
NEVER_LIVE = frozenset({"build_failed", "update_failed", "canceled", "pre_deploy_failed"})
FAILED = NEVER_LIVE | {"deactivated"}
POLL_S = 10.0
HTTP_TIMEOUT_S = 30.0


class RenderError(Exception):
    pass


@dataclass(frozen=True)
class RenderDeploy:
    id: str
    sha: str
    status: str

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> RenderDeploy:
        d = raw.get("deploy", raw)
        commit = d.get("commit") or {}
        return cls(id=str(d.get("id", "")), sha=str(commit.get("id", "")), status=str(d.get("status", "")))


class RenderClient:
    def __init__(
        self,
        api_key: str,
        service_id: str,
        *,
        http: httpx.AsyncClient | None = None,
        base_url: str = API,
        poll_s: float = POLL_S,
    ) -> None:
        self._key = api_key
        self._service = service_id
        self._http = http
        self._base = base_url.rstrip("/")
        self._poll_s = poll_s

    async def _request(self, method: str, path: str, json: Any = None) -> Any:
        url = f"{self._base}/services/{self._service}{path}"
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        if self._http is not None:
            resp = await self._http.request(method, url, json=json, headers=headers, timeout=HTTP_TIMEOUT_S)
        else:
            async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S) as client:
                resp = await client.request(method, url, json=json, headers=headers)
        if resp.status_code >= 400:
            raise RenderError(f"Render API {method} {path} returned {resp.status_code}")
        return resp.json() if resp.content else None

    async def deploys(self, limit: int = 20) -> list[RenderDeploy]:
        data = await self._request("GET", f"/deploys?limit={limit}")
        return [RenderDeploy.parse(d) for d in data or []]

    async def deploy(self, deploy_id: str) -> RenderDeploy:
        return RenderDeploy.parse(await self._request("GET", f"/deploys/{deploy_id}"))

    async def find_deploy(self, sha: str) -> RenderDeploy | None:
        """The newest deploy of this commit that once went live (prefix match on the SHA)."""
        s = sha.lower()
        for d in await self.deploys():
            c = d.sha.lower()
            if c and (c.startswith(s) or s.startswith(c)) and d.status not in NEVER_LIVE:
                return d
        return None

    async def rollback(self, deploy_id: str) -> RenderDeploy:
        return RenderDeploy.parse(await self._request("POST", "/rollback", json={"deployId": deploy_id}))

    async def restart(self) -> None:
        await self._request("POST", "/restart")

    async def wait_live(self, deploy_id: str, timeout_s: float) -> RenderDeploy:
        deadline = time.monotonic() + timeout_s
        while True:
            d = await self.deploy(deploy_id)
            if d.status == LIVE or d.status in FAILED:
                return d
            if time.monotonic() >= deadline:
                raise TimeoutError(f"deploy {deploy_id} not live after {int(timeout_s)} s")
            await asyncio.sleep(self._poll_s)
