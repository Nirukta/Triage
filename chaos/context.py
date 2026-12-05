# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""`ChaosContext`: clients for quill-ops (chaos and write tokens), Quill admin, GitHub (moves the
`deploy` branch), Render (deploy status, rollback, restart) and Prometheus (read)."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from app.mcp.telemetry.clients.grafana import Prometheus, TelemetrySourceSettings
from app.triage.executor.render import RenderClient
from chaos.settings import ChaosSettings, value

ACTOR = "chaos"
GITHUB_API = "https://api.github.com"


class ChaosError(Exception):
    """A precondition or upstream call failed; the CLI prints the message and exits 1."""


def _check(resp: httpx.Response, what: str) -> Any:
    if resp.status_code >= 400:
        raise ChaosError(f"{what}: HTTP {resp.status_code}: {resp.text[:200]}")
    return resp.json() if resp.content else None


class OpsClient:
    """quill-ops at `<target>/quill/ops`: switches with the chaos token, reads with the write token."""

    def __init__(
        self, http: httpx.AsyncClient, base_url: str, chaos_token: str | None, write_token: str | None
    ):
        self._http = http
        self._base = base_url.rstrip("/") + "/quill/ops"
        self._chaos = chaos_token
        self._write = write_token

    def _headers(self, token: str | None, what: str) -> dict[str, str]:
        if not token:
            raise ChaosError(f"{what} needs a token that is not set")
        return {"Authorization": f"Bearer {token}"}

    async def switch(self, name: str, enabled: bool, params: dict[str, Any] | None = None) -> None:
        resp = await self._http.post(
            f"{self._base}/chaos/switch/{name}",
            json={"enabled": enabled, "params": params, "actor": ACTOR},
            headers=self._headers(self._chaos, "QUILL_OPS_CHAOS_TOKEN"),
        )
        _check(resp, f"switch {name}")

    async def flag(self, name: str, enabled: bool) -> None:
        resp = await self._http.post(
            f"{self._base}/flags/{name}",
            json={"enabled": enabled, "actor": ACTOR},
            headers=self._headers(self._chaos, "QUILL_OPS_CHAOS_TOKEN"),
        )
        _check(resp, f"flag {name}")

    async def set_config(self, key: str, *, version: int | None = None, value_: Any = None) -> dict[str, Any]:
        resp = await self._http.put(
            f"{self._base}/config/{key}",
            json={"version": version, "value": value_, "actor": ACTOR},
            headers=self._headers(self._chaos, "QUILL_OPS_CHAOS_TOKEN"),
        )
        return dict(_check(resp, f"config {key}"))

    async def config(self) -> dict[str, dict[str, Any]]:
        resp = await self._http.get(
            f"{self._base}/config", headers=self._headers(self._write, "QUILL_OPS_WRITE_TOKEN")
        )
        return dict(_check(resp, "read config"))

    async def flush_cache(self) -> int:
        resp = await self._http.post(
            f"{self._base}/cache/flush",
            json={"namespace": "answers"},
            headers=self._headers(self._chaos, "QUILL_OPS_CHAOS_TOKEN"),
        )
        return int(_check(resp, "flush cache").get("deleted", 0))


class QuillAdminClient:
    """Quill admin endpoints (`QUILL_ADMIN_TOKEN`)."""

    def __init__(self, http: httpx.AsyncClient, base_url: str, token: str | None):
        self._http = http
        self._base = base_url.rstrip("/") + "/quill/api/admin"
        self._token = token

    def _headers(self) -> dict[str, str]:
        if not self._token:
            raise ChaosError("QUILL_ADMIN_TOKEN is not set")
        return {"Authorization": f"Bearer {self._token}"}

    async def upload_demo(self, path: Path, tags: list[str]) -> str:
        data = await asyncio.to_thread(path.read_bytes)
        return await self.upload_bytes(path.name, data, tags)

    async def upload_bytes(self, filename: str, data: bytes, tags: list[str]) -> str:
        resp = await self._http.post(
            f"{self._base}/demo-documents",
            files={"file": (filename, data, "application/octet-stream")},
            data={"tags[]": tags},
            headers=self._headers(),
        )
        return str(_check(resp, "upload demo document")["id"])

    async def delete(self, document_id: str) -> None:
        resp = await self._http.delete(f"{self._base}/documents/{document_id}", headers=self._headers())
        if resp.status_code != 404:
            _check(resp, "delete document")

    async def reindex(self, changed_since: datetime) -> list[int]:
        resp = await self._http.post(
            f"{self._base}/reindex",
            json={"changed_since": changed_since.isoformat()},
            headers=self._headers(),
        )
        return list(_check(resp, "reindex").get("job_ids", []))


class GitHubClient:
    """Moves the `deploy` branch (Render deploys from it) with `GITHUB_DEPLOY_TOKEN`."""

    def __init__(self, http: httpx.AsyncClient, repo: str | None, token: str | None):
        self._http = http
        self._repo = repo
        self._token = token

    def _url(self, path: str) -> str:
        if not self._repo or not self._token:
            raise ChaosError("GITHUB_REPO and GITHUB_DEPLOY_TOKEN must be set for deploy scenarios")
        return f"{GITHUB_API}/repos/{self._repo}{path}"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/vnd.github+json"}

    async def branch_sha(self, branch: str) -> str:
        resp = await self._http.get(self._url(f"/branches/{branch}"), headers=self._headers())
        return str(_check(resp, f"branch {branch}")["commit"]["sha"])

    async def move_deploy(self, sha: str) -> None:
        resp = await self._http.patch(
            self._url("/git/refs/heads/deploy"), json={"sha": sha, "force": True}, headers=self._headers()
        )
        _check(resp, "move deploy branch")


@dataclass
class ChaosContext:
    settings: ChaosSettings
    http: httpx.AsyncClient
    ops: OpsClient
    admin: QuillAdminClient
    github: GitHubClient
    render: RenderClient | None
    prometheus: Prometheus | None
    clock: Any = field(default=lambda: datetime.now(UTC))

    @classmethod
    def build(cls, settings: ChaosSettings, http: httpx.AsyncClient | None = None) -> ChaosContext:
        client = http or httpx.AsyncClient(timeout=60)
        target = settings.chaos_target_url
        render = None
        key = value(settings.render_api_key)
        if key and settings.render_service_id:
            render = RenderClient(key, settings.render_service_id, http=client)
        prom = None
        if settings.grafana_prom_url and settings.grafana_read_token:
            prom = Prometheus(
                TelemetrySourceSettings(
                    grafana_prom_url=settings.grafana_prom_url,
                    grafana_prom_user=settings.grafana_prom_user,
                    grafana_read_token=settings.grafana_read_token,
                )
            )
        return cls(
            settings=settings,
            http=client,
            ops=OpsClient(
                client, target, value(settings.quill_ops_chaos_token), value(settings.quill_ops_write_token)
            ),
            admin=QuillAdminClient(client, target, value(settings.quill_admin_token)),
            github=GitHubClient(client, settings.github_repo, value(settings.github_deploy_token)),
            render=render,
            prometheus=prom,
        )

    def require_render(self) -> RenderClient:
        if self.render is None:
            raise ChaosError("RENDER_API_KEY and RENDER_SERVICE_ID must be set for this scenario")
        return self.render

    async def live_sha(self) -> str:
        """The commit Render is serving now."""
        for d in await self.require_render().deploys():
            if d.status == "live":
                return d.sha
        raise ChaosError("Render has no live deploy")

    async def deploy_branch(self, branch: str, timeout_s: float = 900) -> tuple[str, str]:
        """Point `deploy` at `branch` and wait until Render serves it; returns (previous, deployed)."""
        render = self.require_render()
        previous = await self.live_sha()
        sha = await self.github.branch_sha(branch)
        await self.github.move_deploy(sha)
        deadline = asyncio.get_running_loop().time() + timeout_s
        while (found := await render.find_deploy(sha)) is None:
            if asyncio.get_running_loop().time() > deadline:
                raise ChaosError(f"Render did not start a deploy of {sha[:12]}")
            await asyncio.sleep(10)
        live = await render.wait_live(found.id, timeout_s)
        if live.status != "live":
            raise ChaosError(f"deploy of {branch} ended {live.status}")
        return previous, sha

    async def query(self, promql: str, at: datetime | None = None) -> float | None:
        """One number from an instant query (the max over series), or None without data."""
        if self.prometheus is None:
            raise ChaosError("GRAFANA_PROM_URL and GRAFANA_READ_TOKEN must be set to check signals")
        rows = await self.prometheus.query(promql, at or self.clock())
        values = [v for _, v in rows if not math.isnan(v)]
        return max(values) if values else None
