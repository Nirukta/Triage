"""Replay seeds (`app/replays.py`): export scrubbing, load-side conversion and seed prefixes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.common.ids import new_id
from app.replays import (
    FORMAT,
    INCIDENT,
    TABLES,
    anonymise_step,
    file_name,
    load_seed,
    prepare,
    scrub,
    seeded,
)

AT = "2026-11-01T12:00:00+00:00"


def make_seed(incident_id: str | None = None) -> dict[str, Any]:
    iid = incident_id or new_id()
    proposal = new_id()
    return {
        "format": FORMAT,
        "incident": {
            "id": iid,
            "human_id": f"INC-T{iid[-6:]}",
            "title": "Chat errors after deploy",
            "severity": "critical",
            "status": "resolved",
            "service": "quill",
            "opened_at": AT,
            "diagnosed_at": AT,
            "resolved_at": AT,
            "triage_version": "test",
            "agent_mode": "multi",
            "prompt_versions": {"orchestrator": 1},
            "tokens_used": 1200,
            "cost_usd": 0.0123,
            "decision": {"outcome": "remediate"},
        },
        "alerts": [
            {
                "id": new_id(),
                "source": "grafana",
                "fingerprint": f"fp-{iid}",
                "name": "QuillChatErrors",
                "labels": {"service": "quill"},
                "starts_at": AT,
                "payload": {},
                "received_at": AT,
                "stale": False,
            }
        ],
        "hypotheses": [
            {
                "id": new_id(),
                "statement": "The deploy broke chat",
                "category": "code_bug",
                "status": "supported",
                "confidence": 0.9,
                "round": 1,
                "evidence_ids": [],
                "updated_at": AT,
            }
        ],
        "evidence": [],
        "agent_steps": [
            {
                "id": new_id(),
                "agent": "orchestrator",
                "step_type": "status",
                "content": {"status": "investigating"},
                "tokens": 0,
                "latency_ms": 5,
                "trace_id": None,
                "at": AT,
            },
            {
                "id": new_id(),
                "agent": "executor",
                "step_type": "approval",
                "content": {"decision": "approve", "by": "on-call approver"},
                "tokens": 0,
                "latency_ms": 0,
                "trace_id": None,
                "at": AT,
            },
        ],
        "proposals": [
            {
                "id": proposal,
                "action": "rollback_deploy",
                "params": {},
                "hash": "ab" * 32,
                "risk": "medium",
                "rationale": "Errors started with the deploy",
                "undo": None,
                "policy_result": {"allowed": True},
                "status": "executed",
                "created_at": AT,
                "expires_at": AT,
            }
        ],
        "approvals": [
            {
                "id": new_id(),
                "proposal_id": proposal,
                "channel": "web",
                "decision": "approve",
                "reason": "matches the evidence",
                "proposal_hash": "ab" * 32,
                "decided_at": AT,
            }
        ],
        "action_executions": [
            {
                "id": new_id(),
                "proposal_id": proposal,
                "idempotency_key": f"key-{iid}",
                "dry_run": True,
                "result": {"ok": True},
                "status": "succeeded",
                "started_at": AT,
                "finished_at": AT,
            }
        ],
        "postmortems": [{"id": new_id(), "markdown": "# Postmortem", "reviewed_at": AT, "updated_at": AT}],
    }


def test_scrub_redacts_values_but_keeps_ids_and_serialises_types() -> None:
    row = {
        "id": "0193f0c2-aaaa-7bbb-8ccc-0123456789ab",
        "hash": "f" * 64,
        "finding": "token=hunter2hunter2 sent by ana@example.com",
        "opened_at": datetime(2026, 11, 1, 12, tzinfo=UTC),
        "cost_usd": Decimal("0.0123"),
        "content": {"log": "Authorization: Bearer sk-abcdefghijklmnop"},
    }
    out = scrub(row)
    assert out["id"] == row["id"]
    assert out["hash"] == row["hash"]
    assert "hunter2" not in out["finding"]
    assert "ana@example.com" not in out["finding"]
    assert out["opened_at"] == "2026-11-01T12:00:00+00:00"
    assert out["cost_usd"] == pytest.approx(0.0123)
    assert "sk-abcdefghijklmnop" not in json.dumps(out["content"])


def test_approval_steps_lose_the_approver() -> None:
    step = {"step_type": "approval", "content": {"decision": "approve", "by": "alice", "channel": "web"}}
    assert anonymise_step(step)["content"] == {
        "decision": "approve",
        "by": "on-call approver",
        "channel": "web",
    }
    other = {"step_type": "status", "content": {"by": "x"}}
    assert anonymise_step(other) is other


def test_file_name() -> None:
    assert file_name("INC-0042") == "inc-0042.json"
    assert file_name("R-INC 7/b") == "r-inc-7-b.json"


def test_prepare_converts_json_timestamps_and_money() -> None:
    seed = make_seed()
    params = prepare(INCIDENT, seed["incident"])
    assert params["opened_at"] == datetime(2026, 11, 1, 12, tzinfo=UTC)
    assert json.loads(params["prompt_versions"]) == {"orchestrator": 1}
    assert params["cost_usd"] == Decimal("0.0123")
    undo = prepare(TABLES["proposals"], seed["proposals"][0])["undo"]
    assert undo is None


def test_seeded_prefixes_are_applied_once() -> None:
    seed = make_seed()
    once = seeded(seed)
    twice = seeded(once)
    assert once["incident"]["human_id"].startswith("R-INC-")
    assert twice["incident"]["human_id"] == once["incident"]["human_id"]
    assert once["alerts"][0]["fingerprint"].startswith("replay:fp-")
    assert twice["action_executions"][0]["idempotency_key"] == once["action_executions"][0]["idempotency_key"]
    assert seed["incident"]["human_id"].startswith("INC-")  # the input is not mutated


async def test_unknown_format_is_refused() -> None:
    with pytest.raises(ValueError, match="format"):
        await load_seed(None, {"format": 99}, replace=False)  # type: ignore[arg-type]
