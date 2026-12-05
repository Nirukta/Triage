"""The executor against a real database (SEC-04, SEC-05): approval required, hash checked, role
re-checked, dry run, idempotency, and finishing an execution interrupted by a restart.

Actions are recorded instead of performed. Audit rows stay behind: `audit_log` is append-only.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.grafana import Annotator, GrafanaSettings
from app.common.ids import new_id
from app.triage.contracts import proposal_hash
from app.triage.executor.executor import Executor, idempotency_key
from tests.integration.test_graph_db import cleanup, make_incident

pytestmark = pytest.mark.integration

ACTION = "flush_cache"
PARAMS: dict[str, Any] = {"namespace": "answers"}


@dataclass
class RecordingActions:
    performed: list[tuple[str, dict[str, Any]]] = field(
        default_factory=lambda: list[tuple[str, dict[str, Any]]]()
    )
    resumed: list[str] = field(default_factory=lambda: list[str]())
    fail: bool = False

    def describe(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"action": action, "params": params}

    @staticmethod
    def timeout_s(action: str) -> float:
        return 5.0

    async def perform(self, action: str, params: dict[str, Any], progress: Any) -> dict[str, Any]:
        self.performed.append((action, params))
        await progress({"step": "started"})
        if self.fail:
            raise RuntimeError("upstream said no")
        return {"deleted": 3, "undo": None}

    async def resume(self, action: str, details: dict[str, Any], started_at: datetime) -> dict[str, Any]:
        self.resumed.append(action)
        return {**details, "restart": "completed"}


def executor(
    engine: AsyncEngine, actions: RecordingActions, *, dry_run: bool, enabled: bool = True
) -> Executor:
    return Executor(
        engine=engine,
        actions=actions,  # type: ignore[arg-type]
        quill_ops=None,  # type: ignore[arg-type]
        write_token=None,
        quill_admin=None,
        admin_token=None,
        annotator=Annotator(GrafanaSettings(grafana_api_url=None, grafana_sa_token=None)),
        actions_enabled=enabled,
        dry_run=dry_run,
        env="dev",
        dry_run_wait_s=0.0,
    )


@dataclass
class Setup:
    incident_id: str
    proposal_id: str
    hash: str
    approver: str
    viewer: str


async def setup(engine: AsyncEngine, *, action: str = ACTION, params: dict[str, Any] | None = None) -> Setup:
    params = PARAMS if params is None else params
    iid = await make_incident(engine)
    approver, viewer = new_id(), new_id()
    pid = f"prop_{new_id().replace('-', '')[:16]}"
    h = proposal_hash(iid, action, params)
    decision = {
        "outcome": "diagnosed",
        "summary": "s",
        "ranked": [
            {
                "id": "h1",
                "statement": "stale cached answers after a prompt change",
                "category": "config",
                "status": "supported",
                "confidence": 0.9,
                "evidence_ids": ["ev_a", "ev_b"],
                "change_ref": "prompt.chat",
            }
        ],
    }
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE triage.incidents SET decision = CAST(:d AS JSONB) WHERE id = :i"),
            {"d": json.dumps(decision), "i": iid},
        )
        for eid, src in (("ev_a", "metrics"), ("ev_b", "config")):
            await conn.execute(
                text(
                    "INSERT INTO triage.evidence (id, incident_id, source, tool, query, finding, summary, full_result) "
                    "VALUES (:id, :i, :s, 't', 'q', 'f', '{}', '{}')"
                ),
                {"id": f"{eid}_{iid[-8:]}", "i": iid, "s": src},
            )
        for uid, role in ((approver, "approver"), (viewer, "viewer")):
            await conn.execute(
                text("INSERT INTO triage.users (id, github_login, role) VALUES (:id, :l, :r)"),
                {"id": uid, "l": f"test-{uid[-12:]}", "r": role},
            )
        await conn.execute(
            text(
                "INSERT INTO triage.proposals (id, incident_id, action, params, hash, risk, rationale, policy_result, "
                "status, expires_at) VALUES (:id, :i, :a, CAST(:p AS JSONB), :h, 'low', 'r', '{}', 'approved', :e)"
            ),
            {
                "id": pid,
                "i": iid,
                "a": action,
                "p": json.dumps(params),
                "h": h,
                "e": datetime.now(UTC) + timedelta(minutes=30),
            },
        )
    # the decision cites evidence IDs that exist for this incident
    decision["ranked"][0]["evidence_ids"] = [f"ev_a_{iid[-8:]}", f"ev_b_{iid[-8:]}"]
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE triage.incidents SET decision = CAST(:d AS JSONB) WHERE id = :i"),
            {"d": json.dumps(decision), "i": iid},
        )
    return Setup(iid, pid, h, approver, viewer)


async def approve(
    engine: AsyncEngine, s: Setup, user: str, *, h: str | None = None, decision: str = "approve"
) -> str:
    aid = new_id()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO triage.approvals (id, proposal_id, user_id, channel, decision, proposal_hash) "
                "VALUES (:id, :p, :u, 'web', :d, :h)"
            ),
            {"id": aid, "p": s.proposal_id, "u": user, "d": decision, "h": h or s.hash},
        )
    return aid


async def teardown(engine: AsyncEngine, s: Setup) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM triage.action_executions WHERE proposal_id = :p"), {"p": s.proposal_id}
        )
    await cleanup(engine, s.incident_id)
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM triage.users WHERE id IN (:a, :v)"), {"a": s.approver, "v": s.viewer}
        )


async def rows(engine: AsyncEngine, s: Setup) -> list[Any]:
    async with engine.connect() as conn:
        return list(
            await conn.execute(
                text("SELECT status, dry_run, result FROM triage.action_executions WHERE proposal_id = :p"),
                {"p": s.proposal_id},
            )
        )


async def proposal_status(engine: AsyncEngine, s: Setup) -> str:
    async with engine.connect() as conn:
        return str(
            await conn.scalar(text("SELECT status FROM triage.proposals WHERE id = :p"), {"p": s.proposal_id})
        )


async def test_check_runs_policies_on_the_snapshot(engine: AsyncEngine) -> None:
    s = await setup(engine)
    try:
        ok = await executor(engine, RecordingActions(), dry_run=True).check(s.incident_id, ACTION, PARAMS)
        assert ok.allowed, ok
        off = await executor(engine, RecordingActions(), dry_run=True, enabled=False).check(
            s.incident_id, "drop_tables", {}
        )
        assert not off.allowed
        assert {"not_allowlisted", "actions_disabled"} <= set(off.reasons)
        # this incident's own proposal is awaiting approval → single flight blocks another one
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE triage.proposals SET status = 'awaiting_approval' WHERE id = :p"),
                {"p": s.proposal_id},
            )
        busy = await executor(engine, RecordingActions(), dry_run=True).check(s.incident_id, ACTION, PARAMS)
        assert busy.reasons == ["pending_exists"]
    finally:
        await teardown(engine, s)


async def test_run_requires_an_approval(engine: AsyncEngine) -> None:
    s = await setup(engine)
    actions = RecordingActions()
    try:
        res = await executor(engine, actions, dry_run=False).run(s.proposal_id, s.hash, new_id())
        assert res.status == "failed" and res.details["refused"] == "approval_missing"
        assert actions.performed == [] and await rows(engine, s) == []
        assert await proposal_status(engine, s) == "failed"
    finally:
        await teardown(engine, s)


async def test_run_rejects_a_changed_hash(engine: AsyncEngine) -> None:
    s = await setup(engine)
    actions = RecordingActions()
    try:
        aid = await approve(engine, s, s.approver)
        res = await executor(engine, actions, dry_run=False).run(s.proposal_id, "0" * 64, aid)
        assert res.details["refused"] == "hash_mismatch"
        stale = await approve_other_hash(engine, s)
        res2 = await executor(engine, actions, dry_run=False).run(s.proposal_id, s.hash, stale)
        assert res2.details["refused"] in ("approval_missing", "hash_mismatch")
        assert actions.performed == []
    finally:
        await teardown(engine, s)


async def approve_other_hash(engine: AsyncEngine, s: Setup) -> str:
    """An approval row recorded against an older hash (replaces the first approval)."""
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM triage.approvals WHERE proposal_id = :p"), {"p": s.proposal_id})
    return await approve(engine, s, s.approver, h="f" * 64)


async def test_run_rechecks_the_approvers_role(engine: AsyncEngine) -> None:
    s = await setup(engine)
    actions = RecordingActions()
    try:
        aid = await approve(engine, s, s.viewer)
        res = await executor(engine, actions, dry_run=False).run(s.proposal_id, s.hash, aid)
        assert res.details["refused"] == "not_approver" and actions.performed == []
    finally:
        await teardown(engine, s)


async def test_dry_run_is_idempotent(engine: AsyncEngine) -> None:
    s = await setup(engine)
    actions = RecordingActions()
    try:
        aid = await approve(engine, s, s.approver)
        ex = executor(engine, actions, dry_run=True)
        first = await ex.run(s.proposal_id, s.hash, aid)
        second = await ex.run(s.proposal_id, s.hash, aid)
        assert first.status == second.status == "succeeded"
        assert first.dry_run and first.details["would"]["action"] == ACTION
        assert second.details == first.details
        assert actions.performed == []
        assert len(await rows(engine, s)) == 1
        assert await proposal_status(engine, s) == "executed"
    finally:
        await teardown(engine, s)


async def test_real_run_performs_once_and_records_failures(engine: AsyncEngine) -> None:
    s = await setup(engine)
    actions = RecordingActions()
    try:
        aid = await approve(engine, s, s.approver)
        res = await executor(engine, actions, dry_run=False).run(s.proposal_id, s.hash, aid)
        assert res.status == "succeeded" and res.details["deleted"] == 3 and not res.dry_run
        again = await executor(engine, actions, dry_run=False).run(s.proposal_id, s.hash, aid)
        assert again.status == "succeeded" and len(actions.performed) == 1
        [(status, dry, result)] = await rows(engine, s)
        assert (status, dry) == ("succeeded", False) and result["deleted"] == 3
    finally:
        await teardown(engine, s)

    s = await setup(engine)
    failing = RecordingActions(fail=True)
    try:
        aid = await approve(engine, s, s.approver)
        res = await executor(engine, failing, dry_run=False).run(s.proposal_id, s.hash, aid)
        assert res.status == "failed" and res.details["error"] == "RuntimeError"
        assert await proposal_status(engine, s) == "failed"
    finally:
        await teardown(engine, s)


async def test_interrupted_execution_is_finished_after_restart(engine: AsyncEngine) -> None:
    s = await setup(engine, action="restart_service", params={})
    actions = RecordingActions()
    try:
        aid = await approve(engine, s, s.approver)
        async with engine.begin() as conn:  # the process died right after asking Render to restart
            await conn.execute(
                text(
                    "INSERT INTO triage.action_executions (id, proposal_id, idempotency_key, dry_run, status, result) "
                    "VALUES (:id, :p, :k, false, 'running', CAST(:r AS JSONB))"
                ),
                {
                    "id": new_id(),
                    "p": s.proposal_id,
                    "k": idempotency_key(s.proposal_id, s.hash),
                    "r": json.dumps({"restart": "requested"}),
                },
            )
        res = await executor(engine, actions, dry_run=False).run(s.proposal_id, s.hash, aid)
        assert res.status == "succeeded" and res.details["restart"] == "completed"
        assert actions.resumed == ["restart_service"] and actions.performed == []
        assert await proposal_status(engine, s) == "executed"
    finally:
        await teardown(engine, s)
