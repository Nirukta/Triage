"""How each action is carried out (spec section 10, "Actions").

quill-ops changes go through `QuillOps` with the write token; document actions through
`QuillAdmin` with the admin token; rollback and restart through the Render API. Every method
returns a details dict that includes the undo step when one exists.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.logging import get_logger
from app.quill.admin import QuillAdmin
from app.quill_ops.interface import QuillOps
from app.triage.contracts import ActionName
from app.triage.executor.actions import params as P
from app.triage.executor.render import LIVE, RenderClient

log = get_logger(__name__)

ACTOR = "triage-executor"
ROLLBACK_WAIT_S = 15 * 60

Progress = Callable[[dict[str, Any]], Awaitable[None]]
Migrator = Callable[[str], Awaitable[str | None]]


class ActionUnavailable(Exception):
    """A credential or client the action needs is not configured."""


class Actions:
    def __init__(
        self,
        *,
        engine: AsyncEngine,
        quill_ops: QuillOps,
        write_token: str | None,
        quill_admin: QuillAdmin | None,
        admin_token: str | None,
        render: RenderClient | None,
        current_revision: Callable[[], Awaitable[str | None]] | None = None,
        downgrade: Migrator | None = None,
    ) -> None:
        self._engine = engine
        self._ops = quill_ops
        self._write = write_token
        self._admin = quill_admin
        self._admin_token = admin_token
        self._render = render
        self._current_revision = current_revision
        self._downgrade = downgrade

    # ------------------------------------------------------------ helpers
    def _need_write(self) -> str:
        if not self._write:
            raise ActionUnavailable("QUILL_OPS_WRITE_TOKEN is not set")
        return self._write

    def _need_admin(self) -> tuple[QuillAdmin, str]:
        if self._admin is None or not self._admin_token:
            raise ActionUnavailable("QUILL_ADMIN_TOKEN is not set")
        return self._admin, self._admin_token

    def _need_render(self) -> RenderClient:
        if self._render is None:
            raise ActionUnavailable("RENDER_API_KEY or RENDER_SERVICE_ID is not set")
        return self._render

    @staticmethod
    def timeout_s(action: str) -> float:
        return ROLLBACK_WAIT_S + 60 if action == ActionName.rollback_deploy else 60.0

    def describe(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """What a dry run reports it would do."""
        calls = {
            "rollback_deploy": "alembic downgrade to the target's head if needed, then Render rollback",
            "revert_config": "PUT quill-ops /ops/config/{key} with the given version",
            "restart_service": "Render POST /v1/services/{id}/restart",
            "toggle_flag": "POST quill-ops /ops/flags/{name}",
            "switch_llm_fallback": "PUT quill-ops /ops/config/llm.fallback_enabled",
            "flush_cache": "POST quill-ops /ops/cache/flush",
            "pause_ingestion": "POST quill-ops /ops/flags/ingestion_paused",
            "quarantine_document": "POST quill-api /api/admin/documents/{id}/quarantine",
            "reindex_documents": "POST quill-api /api/admin/reindex",
        }
        return {"action": action, "params": params, "call": calls.get(action, "unknown")}

    # ------------------------------------------------------------ perform
    async def perform(self, action: str, params: dict[str, Any], progress: Progress) -> dict[str, Any]:
        name = ActionName(action)
        p = P.parse(name, params)
        if isinstance(p, P.RollbackDeploy):
            return await self._rollback(p, progress)
        if isinstance(p, P.RevertConfig):
            res = await self._ops.set_config(self._need_write(), p.key, actor=ACTOR, version=p.version)
            prev = res.get("previous_version")
            return {
                **res,
                "undo": {"action": "revert_config", "params": {"key": p.key, "version": prev}}
                if prev
                else None,
            }
        if isinstance(p, P.RestartService):
            await self._need_render().restart()
            return {"restart": "requested", "undo": None}
        if isinstance(p, P.ToggleFlag):
            return await self._flag(p.name, p.enabled)
        if isinstance(p, P.PauseIngestion):
            return await self._flag("ingestion_paused", p.paused)
        if isinstance(p, P.SwitchLlmFallback):
            res = await self._ops.set_config(
                self._need_write(), "llm.fallback_enabled", actor=ACTOR, value=p.enabled
            )
            undo = {"action": "switch_llm_fallback", "params": {"enabled": not p.enabled}}
            return {**res, "undo": undo}
        if isinstance(p, P.FlushCache):
            deleted = await self._ops.flush_cache(self._need_write(), p.namespace, ACTOR)
            return {"namespace": p.namespace, "deleted": deleted, "undo": None}
        if isinstance(p, P.QuarantineDocument):
            admin, token = self._need_admin()
            await admin.quarantine(token, p.document_id, p.reason)
            return {"document_id": p.document_id, "quarantined": True, "undo": {"release": p.document_id}}
        if isinstance(p, P.ReindexDocuments):
            admin, token = self._need_admin()
            jobs = await admin.reindex(token, p.document_ids, p.changed_since)
            return {"jobs": len(jobs), "undo": None}
        raise ActionUnavailable(f"no implementation for {action}")  # pragma: no cover - enum is exhaustive

    async def _flag(self, name: str, enabled: bool) -> dict[str, Any]:
        flag = await self._ops.set_flag(self._need_write(), name, enabled=enabled, actor=ACTOR)
        return {
            "flag": name,
            "enabled": flag.enabled,
            "undo": {"action": "toggle_flag", "params": {"name": name, "enabled": not enabled}},
        }

    async def _rollback(self, p: P.RollbackDeploy, progress: Progress) -> dict[str, Any]:
        render = self._need_render()
        token = self._need_write()
        deploys = await self._ops.deploys(token, None)
        target = next((d for d in reversed(deploys) if str(d["sha"]).startswith(p.sha[:7])), None)
        current = deploys[-1] if deploys else None
        details: dict[str, Any] = {
            "target_sha": target["sha"] if target else p.sha,
            "undo": {"action": "rollback_deploy", "params": {"sha": current["sha"]}} if current else None,
        }
        head = target.get("alembic_head") if target else None
        if head and self._current_revision is not None and self._downgrade is not None:
            now_rev = await self._current_revision()
            if now_rev and now_rev != head:
                await self._downgrade(head)
                details["migrated"] = {"from": now_rev, "to": head}
                await progress(details)
        found = await render.find_deploy(p.sha)
        if found is None:
            raise RuntimeError(f"Render has no deploy of {p.sha[:12]}")
        new = await render.rollback(found.id)
        details["render_deploy_id"] = new.id
        await progress(details)  # written before Render restarts this process
        return await self._wait(new.id, details)

    async def _wait(self, deploy_id: str, details: dict[str, Any]) -> dict[str, Any]:
        final = await self._need_render().wait_live(deploy_id, ROLLBACK_WAIT_S)
        details["render_status"] = final.status
        if final.status != LIVE:
            raise RuntimeError(f"Render deploy {deploy_id} ended as {final.status}")
        return details

    # ------------------------------------------------------------ after a restart
    async def resume(self, action: str, details: dict[str, Any], started_at: datetime) -> dict[str, Any]:
        """Finish an execution whose process was restarted mid-action (rollback or restart)."""
        if action == ActionName.rollback_deploy and details.get("render_deploy_id"):
            return await self._wait(str(details["render_deploy_id"]), dict(details))
        if action == ActionName.restart_service:
            async with self._engine.connect() as conn:
                booted = await conn.scalar(
                    text(
                        "SELECT at FROM quill.ops_events WHERE kind = 'service' "
                        "AND new_value->>'action' = 'start' AND at > :t ORDER BY at LIMIT 1"
                    ),
                    {"t": started_at},
                )
            if booted is None:
                raise RuntimeError("no restart was recorded after the request")
            return {**details, "restart": "completed", "booted_at": booted.isoformat()}
        raise RuntimeError("the action was interrupted before it finished; check the target state")
