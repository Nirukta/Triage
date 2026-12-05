"""Token-checked Python interface to quill-ops (spec section 16).

Writes to quill-ops always go through a token check, even in-process: the executor passes its
write token, the chaos CLI (over HTTP) its chaos token. Reads need the read token (mcp-changes).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.common.auth.service_tokens import ServiceTokens
from app.common.errors import Unauthorized
from app.quill_ops.store import Flag, OpsStore


class QuillOps:
    def __init__(self, store: OpsStore, tokens: ServiceTokens) -> None:
        self.store = store
        self._tokens = tokens

    def _require(self, ok: bool) -> None:
        if not ok:
            raise Unauthorized("Invalid or missing quill-ops token")

    # ------------------------------------------------------------ read token
    def _read(self, token: str | None) -> None:
        self._require(self._tokens.accepts(("ops_read", "ops_write"), token))

    async def config(self, token: str | None) -> dict[str, Any]:
        self._read(token)
        return await self.store.active_config()

    async def config_history(self, token: str | None, since: datetime | None) -> list[dict[str, Any]]:
        self._read(token)
        return await self.store.config_history(since)

    async def events(
        self, token: str | None, since: datetime | None, kind: str | None
    ) -> list[dict[str, Any]]:
        self._read(token)
        return await self.store.events(since, kind)

    async def flags(self, token: str | None) -> list[dict[str, Any]]:
        self._read(token)
        return await self.store.visible_flags()

    async def deploys(self, token: str | None, since: datetime | None) -> list[dict[str, Any]]:
        self._read(token)
        return await self.store.deploys(since)

    # ------------------------------------------------------------ write token
    async def set_config(
        self, token: str | None, key: str, *, actor: str, version: int | None = None, value: Any = None
    ) -> dict[str, Any]:
        self._require(self._tokens.verify("ops_write", token) or self._tokens.verify("ops_chaos", token))
        return await self.store.set_config(key, actor=actor, version=version, value=value)

    async def set_flag(self, token: str | None, name: str, *, enabled: bool, actor: str) -> Flag:
        self._require(self._tokens.verify("ops_write", token) or self._tokens.verify("ops_chaos", token))
        return await self.store.set_flag(name, enabled=enabled, actor=actor, hidden=False)

    async def flush_cache(self, token: str | None, namespace: str, actor: str) -> int:
        self._require(self._tokens.verify("ops_write", token) or self._tokens.verify("ops_chaos", token))
        return await self.store.flush_answer_cache(namespace, actor)

    async def record_deploy(
        self, token: str | None, sha: str, actor: str, workflow_run_url: str | None
    ) -> None:
        self._require(self._tokens.verify("ops_write", token))
        await self.store.record_event(
            "deploy", sha, {"sha": sha, "workflow_run_url": workflow_run_url}, actor
        )

    # ------------------------------------------------------------ chaos token
    async def set_switch(
        self, token: str | None, name: str, *, enabled: bool, params: dict[str, Any] | None, actor: str
    ) -> Flag:
        self._require(self._tokens.verify("ops_chaos", token))
        return await self.store.set_flag(name, enabled=enabled, params=params, actor=actor, hidden=True)
