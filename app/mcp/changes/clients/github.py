"""Read-only GitHub REST client for mcp-changes (commits, diffs, compares, file contents).

Uses `GITHUB_READ_TOKEN` (contents: read) and a 20 s timeout. Responses are cached in-process by
URL: commits and file contents at a SHA never change.
"""

from __future__ import annotations

import base64
from typing import Any

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.common.settings import settings_config
from app.mcp.toolkit import UPSTREAM_TIMEOUT_S, ToolFailure

API = "https://api.github.com"
_CACHE_MAX = 256


class GitHubSettings(BaseSettings):
    model_config = settings_config()

    github_repo: str | None = None
    github_read_token: SecretStr | None = None


class GitHub:
    def __init__(self, settings: GitHubSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.repo = settings.github_repo or ""
        self._token = settings.github_read_token.get_secret_value() if settings.github_read_token else None
        self._transport = transport
        self._cache: dict[str, Any] = {}

    @property
    def configured(self) -> bool:
        return bool(self.repo and self._token)

    def commit_url(self, sha: str) -> str:
        return f"https://github.com/{self.repo}/commit/{sha}"

    async def _get(self, path: str, params: dict[str, Any] | None = None, *, cache: bool = True) -> Any:
        if not self.configured:
            raise ToolFailure("upstream_error", "GitHub is not configured")
        key = f"{path}?{sorted((params or {}).items())}"
        if cache and key in self._cache:
            return self._cache[key]
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with httpx.AsyncClient(
            base_url=API, timeout=UPSTREAM_TIMEOUT_S, transport=self._transport
        ) as http:
            try:
                resp = await http.get(path, params=params, headers=headers)
            except httpx.TimeoutException as exc:
                raise TimeoutError from exc
            except httpx.HTTPError as exc:
                raise ToolFailure("upstream_error", f"{type(exc).__name__} talking to GitHub") from exc
        if resp.status_code in (404, 422):
            raise ToolFailure("not_found", "GitHub has no such commit, path or range")
        if resp.status_code >= 400:
            raise ToolFailure("upstream_error", f"GitHub HTTP {resp.status_code}")
        body = resp.json()
        if cache:
            if len(self._cache) >= _CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = body
        return body

    async def commit(self, sha: str) -> dict[str, Any]:
        return dict(await self._get(f"/repos/{self.repo}/commits/{sha}"))

    async def compare(self, base: str, head: str) -> dict[str, Any]:
        return dict(await self._get(f"/repos/{self.repo}/compare/{base}...{head}"))

    async def list_dir(self, path: str, ref: str) -> list[dict[str, Any]]:
        body = await self._get(f"/repos/{self.repo}/contents/{path}", {"ref": ref})
        return list(body) if isinstance(body, list) else []  # pyright: ignore[reportUnknownArgumentType]

    async def file_text(self, path: str, ref: str) -> str:
        body = await self._get(f"/repos/{self.repo}/contents/{path}", {"ref": ref})
        if not isinstance(body, dict) or body.get("encoding") != "base64":  # pyright: ignore[reportUnknownMemberType]
            raise ToolFailure("not_found", f"{path} is not a file at {ref[:7]}")
        return base64.b64decode(str(body["content"])).decode("utf-8", "replace")  # pyright: ignore[reportUnknownArgumentType]
