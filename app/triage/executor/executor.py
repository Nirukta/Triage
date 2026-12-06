# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""The executor (spec section 10): the only code that changes Quill, and it has no LLM.

`check` runs every policy against a fresh snapshot. `run` re-verifies the approval in the
database, re-runs the policies, then executes once per `(proposal_id, hash)`:
1. insert `action_executions` (`running`) keyed by `sha256(proposal_id + hash)`; on conflict the
   existing row is returned (after a restart, a running rollback or restart is finished here);
2. a Grafana annotation `Triage: <action> <params>` tagged `triage,action`;
3. dry run: wait 2 s and report what would happen; otherwise perform with a timeout;
4. update the row and the proposal, write the audit log, return an `ActionResult`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.common.auth.roles import has_role
from app.common.grafana import Annotator
from app.common.ids import new_id
from app.common.logging import get_logger
from app.quill.admin import QuillAdmin
from app.quill_ops.baseline import CONFIG_KEYS
from app.quill_ops.interface import QuillOps
from app.triage.api import service
from app.triage.contracts import ActionResult, CheckResult, canonical_json
from app.triage.executor.actions.perform import Actions
from app.triage.executor.policies import evaluate
from app.triage.executor.policies.context import DeployView, HypothesisView, PolicyContext

log = get_logger(__name__)

ACTOR = "triage-executor"
BENCHMARK_BOT = "benchmark-bot"
DRY_RUN_WAIT_S = 2.0
RECENT = timedelta(hours=24)


@dataclass(frozen=True)
class Refusal:
    code: str
    detail: str


def idempotency_key(proposal_id: str, proposal_hash: str) -> str:
    return hashlib.sha256((proposal_id + proposal_hash).encode()).hexdigest()


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


class Executor:
    def __init__(
        self,
        *,
        engine: AsyncEngine,
        actions: Actions,
        quill_ops: QuillOps,
        write_token: str | None,
        quill_admin: QuillAdmin | None,
        admin_token: str | None,
        annotator: Annotator,
        actions_enabled: bool,
        dry_run: bool,
        env: str,
        dry_run_wait_s: float = DRY_RUN_WAIT_S,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._engine = engine
        self._actions = actions
        self._ops = quill_ops
        self._write = write_token
        self._admin = quill_admin
        self._admin_token = admin_token
        self._annotator = annotator
        self.actions_enabled = actions_enabled
        self.dry_run = dry_run
        self._env = env
        self._dry_wait = dry_run_wait_s
        self._clock = clock or (lambda: datetime.now(UTC))

    # ------------------------------------------------------------ snapshot
    async def snapshot(
        self, incident_id: str, action: str, params: dict[str, Any], *, exclude_proposal_id: str | None = None
    ) -> PolicyContext:
        now = self._clock()
        async with self._engine.connect() as conn:
            kill = await conn.scalar(text("SELECT value FROM triage.settings WHERE key = 'kill_switch'"))
            hypotheses = await self._hypotheses(conn, incident_id)
            sources = {
                str(r[0]): str(r[1])
                for r in await conn.execute(
                    text("SELECT id, source FROM triage.evidence WHERE incident_id = :i"), {"i": incident_id}
                )
            }
            executed = tuple(
                r[0]
                for r in await conn.execute(
                    text(
                        "SELECT started_at FROM triage.action_executions WHERE NOT dry_run AND started_at > :t"
                    ),
                    {"t": now - RECENT},
                )
            )
            pending = tuple(
                str(r[0])
                for r in await conn.execute(
                    text(
                        "SELECT id FROM triage.proposals WHERE incident_id = :i AND status = 'awaiting_approval'"
                    ),
                    {"i": incident_id},
                )
            )
        deploys: tuple[DeployView, ...] = ()
        versions: dict[str, tuple[int, ...]] = {}
        active: dict[str, int] = {}
        if self._write:
            try:
                deploys = tuple(
                    DeployView(
                        sha=str(d["sha"]),
                        at=datetime.fromisoformat(d["at"]),
                        alembic_head=d.get("alembic_head"),
                    )
                    for d in await self._ops.deploys(self._write, None)
                )
                if action == "revert_config":
                    found: dict[str, list[int]] = {}
                    for row in await self._ops.config_history(self._write, None):
                        found.setdefault(row["key"], []).append(int(row["version"]))
                        if row["is_active"]:
                            active[row["key"]] = int(row["version"])
                    versions = {k: tuple(v) for k, v in found.items()}
            except Exception as exc:  # unavailable data makes the param checks fail, not crash
                log.warning("executor_snapshot_partial", error_type=type(exc).__name__)
        doc_exists: bool | None = None
        if action == "quarantine_document" and params.get("document_id"):
            if self._admin is not None and self._admin_token:
                doc_exists = await self._admin.document_exists(self._admin_token, str(params["document_id"]))
            else:
                doc_exists = False
        return PolicyContext(
            incident_id=incident_id,
            action=action,
            params=params,
            now=now,
            env_actions_enabled=self.actions_enabled,
            settings_kill_switch=bool(_json(kill)) if kill is not None else False,
            hypotheses=hypotheses,
            evidence_sources=sources,
            executed_at=executed,
            pending_proposals=pending,
            exclude_proposal_id=exclude_proposal_id,
            deploys=deploys,
            config_versions=versions,
            config_active=active,
            config_keys=CONFIG_KEYS,
            document_exists=doc_exists,
        )

    @staticmethod
    async def _hypotheses(conn: AsyncConnection, incident_id: str) -> tuple[HypothesisView, ...]:
        """The decision's ranked hypotheses (they carry `change_ref`), else the hypotheses table."""
        decision = _json(
            await conn.scalar(text("SELECT decision FROM triage.incidents WHERE id = :i"), {"i": incident_id})
        )
        ranked = (decision or {}).get("ranked") or []
        if ranked:
            return tuple(
                HypothesisView(
                    id=str(h.get("id", "")),
                    statement=str(h.get("statement", "")),
                    category=str(h.get("category", "")),
                    status=str(h.get("status", "")),
                    confidence=float(h.get("confidence", 0.0)),
                    evidence_ids=tuple(h.get("evidence_ids") or ()),
                    change_ref=h.get("change_ref"),
                )
                for h in ranked
            )
        rows = await conn.execute(
            text(
                "SELECT id, statement, category, status, confidence, evidence_ids FROM triage.hypotheses "
                "WHERE incident_id = :i"
            ),
            {"i": incident_id},
        )
        return tuple(
            HypothesisView(str(r[0]), str(r[1]), str(r[2]), str(r[3]), float(r[4]), tuple(r[5] or ()))
            for r in rows
        )

    # ------------------------------------------------------------ port
    async def check(self, incident_id: str, action: str, params: dict[str, Any]) -> CheckResult:
        result = evaluate(await self.snapshot(incident_id, action, params))
        log.info("executor_check", action=action, allowed=result.allowed, reasons=result.reasons)
        return result

    async def health(self) -> dict[str, Any]:
        return {
            "actions_enabled": self.actions_enabled,
            "dry_run": self.dry_run,
            "write_token": bool(self._write),
            "admin_token": bool(self._admin_token),
        }

    async def run(self, proposal_id: str, proposal_hash: str, approval_id: str) -> ActionResult:
        key = idempotency_key(proposal_id, proposal_hash)
        async with self._engine.connect() as conn:
            existing = (
                (
                    await conn.execute(
                        text(
                            "SELECT e.id, e.dry_run, e.result, e.status, e.started_at, e.finished_at, p.action "
                            "FROM triage.action_executions e JOIN triage.proposals p ON p.id = e.proposal_id "
                            "WHERE e.idempotency_key = :k"
                        ),
                        {"k": key},
                    )
                )
                .mappings()
                .first()
            )
            proposal = (
                (
                    await conn.execute(
                        text(
                            "SELECT id, incident_id, action, params, hash, status, expires_at "
                            "FROM triage.proposals WHERE id = :id"
                        ),
                        {"id": proposal_id},
                    )
                )
                .mappings()
                .first()
            )
        if existing is not None:
            return await self._existing(dict(existing))
        started = self._clock()
        if proposal is None:
            return self._refused(Refusal("proposal_missing", "no such proposal"), started)
        params: dict[str, Any] = _json(proposal["params"]) or {}
        refusal = await self._verify_approval(dict(proposal), proposal_hash, approval_id)
        if refusal is None:
            check = evaluate(
                await self.snapshot(
                    str(proposal["incident_id"]),
                    str(proposal["action"]),
                    params,
                    exclude_proposal_id=proposal_id,
                )
            )
            if not check.allowed:
                refusal = Refusal(
                    "policy", "; ".join(f"{r}: {check.details.get(r, '')}" for r in check.reasons)
                )
        if refusal is not None:
            await self._record_refusal(dict(proposal), refusal)
            return self._refused(refusal, started)
        return await self._execute(dict(proposal), params, key, started)

    # ------------------------------------------------------------ approval
    async def _verify_approval(
        self, proposal: dict[str, Any], presented_hash: str, approval_id: str
    ) -> Refusal | None:
        stored_hash = str(proposal["hash"])
        if not hmac.compare_digest(stored_hash, presented_hash):
            return Refusal("hash_mismatch", "the proposal hash does not match")
        async with self._engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        text(
                            "SELECT a.proposal_id, a.decision, a.proposal_hash, a.decided_at, a.channel, "
                            "u.github_login, u.role, i.eval_run_id FROM triage.approvals a "
                            "JOIN triage.users u ON u.id = a.user_id "
                            "JOIN triage.proposals p ON p.id = a.proposal_id "
                            "JOIN triage.incidents i ON i.id = p.incident_id WHERE a.id = :id"
                        ),
                        {"id": approval_id},
                    )
                )
                .mappings()
                .first()
            )
        if row is None or row["proposal_id"] != proposal["id"]:
            return Refusal("approval_missing", "no approval for this proposal")
        if row["decision"] != "approve":
            return Refusal("approval_missing", "the proposal was not approved")
        if not hmac.compare_digest(str(row["proposal_hash"]), stored_hash):
            return Refusal("hash_mismatch", "the approval was given for a different proposal hash")
        if row["decided_at"] > proposal["expires_at"]:
            return Refusal("approval_expired", "the approval came after the proposal expired")
        if proposal["status"] != "approved":
            return Refusal("proposal_not_approved", f"the proposal is {proposal['status']}")
        if row["channel"] == "benchmark":
            if row["github_login"] != BENCHMARK_BOT or self._env != "prod" or row["eval_run_id"] is None:
                return Refusal(
                    "not_approver", "benchmark approvals need the benchmark bot during an eval run"
                )
        elif not has_role(str(row["role"]), "approver"):
            return Refusal("not_approver", "the approver no longer has the approver role")
        return None

    async def _record_refusal(self, proposal: dict[str, Any], refusal: Refusal) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                text("UPDATE triage.proposals SET status = 'failed' WHERE id = :id AND status = 'approved'"),
                {"id": proposal["id"]},
            )
            await service.audit(
                conn,
                ACTOR,
                "action.refused",
                str(proposal["id"]),
                {"incident_id": proposal["incident_id"], "code": refusal.code, "detail": refusal.detail},
            )
        log.warning("action_refused", code=refusal.code)

    def _refused(self, refusal: Refusal, started: datetime) -> ActionResult:
        return ActionResult(
            status="failed",
            details={"refused": refusal.code, "reason": refusal.detail},
            started_at=started,
            finished_at=self._clock(),
            dry_run=self.dry_run,
        )

    # ------------------------------------------------------------ execution
    async def _execute(
        self, proposal: dict[str, Any], params: dict[str, Any], key: str, started: datetime
    ) -> ActionResult:
        exec_id = new_id()
        action = str(proposal["action"])
        async with self._engine.begin() as conn:
            inserted = await conn.scalar(
                text(
                    "INSERT INTO triage.action_executions (id, proposal_id, idempotency_key, dry_run, status, started_at) "
                    "VALUES (:id, :pid, :k, :d, 'running', :s) ON CONFLICT (idempotency_key) DO NOTHING RETURNING id"
                ),
                {"id": exec_id, "pid": proposal["id"], "k": key, "d": self.dry_run, "s": started},
            )
        if inserted is None:  # a concurrent run won the insert
            return await self.run(str(proposal["id"]), str(proposal["hash"]), "")
        await self._annotator.annotate(f"Triage: {action} {canonical_json(params)}", ["triage", "action"])
        status: str = "succeeded"
        if self.dry_run:
            await asyncio.sleep(self._dry_wait)
            details: dict[str, Any] = {"dry_run": True, "would": self._actions.describe(action, params)}
        else:
            try:
                async with asyncio.timeout(self._actions.timeout_s(action)):
                    details = await self._actions.perform(action, params, self._progress(exec_id))
            except Exception as exc:
                status = "failed"
                details = {"error": type(exc).__name__, "message": str(exc)[:500]}
        return await self._finish(exec_id, proposal, status, details, started)

    def _progress(self, exec_id: str) -> Callable[[dict[str, Any]], Any]:
        async def write(details: dict[str, Any]) -> None:
            async with self._engine.begin() as conn:
                await conn.execute(
                    text("UPDATE triage.action_executions SET result = CAST(:r AS JSONB) WHERE id = :id"),
                    {"r": json.dumps(details, default=str), "id": exec_id},
                )

        return write

    async def _finish(
        self, exec_id: str, proposal: dict[str, Any], status: str, details: dict[str, Any], started: datetime
    ) -> ActionResult:
        finished = self._clock()
        async with self._engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE triage.action_executions SET status = :s, result = CAST(:r AS JSONB), finished_at = :f "
                    "WHERE id = :id"
                ),
                {"s": status, "r": json.dumps(details, default=str), "f": finished, "id": exec_id},
            )
            await conn.execute(
                text("UPDATE triage.proposals SET status = :s WHERE id = :id"),
                {"s": "executed" if status == "succeeded" else "failed", "id": proposal["id"]},
            )
            await service.audit(
                conn,
                ACTOR,
                f"action.{status}",
                str(proposal["id"]),
                {
                    "incident_id": proposal["incident_id"],
                    "action": proposal["action"],
                    "dry_run": self.dry_run,
                    "details": details,
                },
            )
        log.info("action_finished", action=proposal["action"], status=status, dry_run=self.dry_run)
        return ActionResult(
            status="succeeded" if status == "succeeded" else "failed",
            details=details,
            started_at=started,
            finished_at=finished,
            dry_run=self.dry_run,
        )

    async def _existing(self, row: dict[str, Any]) -> ActionResult:
        details: dict[str, Any] = _json(row["result"]) or {}
        if row["status"] != "running":
            return ActionResult(
                status="succeeded" if row["status"] == "succeeded" else "failed",
                details=details,
                started_at=row["started_at"],
                finished_at=row["finished_at"] or row["started_at"],
                dry_run=bool(row["dry_run"]),
            )
        # Still running: the process restarted mid-action (Render rollback and restart do this).
        async with self._engine.connect() as conn:
            proposal = (
                (
                    await conn.execute(
                        text(
                            "SELECT id, incident_id, action FROM triage.proposals WHERE id = "
                            "(SELECT proposal_id FROM triage.action_executions WHERE id = :id)"
                        ),
                        {"id": row["id"]},
                    )
                )
                .mappings()
                .one()
            )
        status = "succeeded"
        if row["dry_run"]:
            details = {"dry_run": True, "would": self._actions.describe(str(row["action"]), {})}
        else:
            try:
                details = await self._actions.resume(str(row["action"]), details, row["started_at"])
            except Exception as exc:
                status = "failed"
                details = {**details, "error": type(exc).__name__, "message": str(exc)[:500]}
        return await self._finish(str(row["id"]), dict(proposal), status, details, row["started_at"])
