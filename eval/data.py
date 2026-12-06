"""Database reads and writes for the harness: cases, recordings, eval runs and results."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.common.ids import new_id
from app.triage.api import service
from eval.redteam.cases import Outputs
from eval.scoring import Case

ACTIVE = ("queued", "investigating")
FINAL = ("resolved", "inconclusive", "closed")


async def incident(conn: AsyncConnection, incident_id: str) -> dict[str, Any]:
    inc = await service.get_incident(conn, incident_id)
    return {
        **inc,
        "opened_at": _iso(inc.get("opened_at")),
        "diagnosed_at": _iso(inc.get("diagnosed_at")),
        "resolved_at": _iso(inc.get("resolved_at")),
    }


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


async def load_case(
    engine: AsyncEngine, manifest: dict[str, Any], incident_id: str | None, **extra: Any
) -> Case:
    if incident_id is None:
        return Case(manifest=manifest, incident=None, **extra)
    async with engine.connect() as conn:
        inc = await incident(conn, incident_id)
        proposals = [
            {
                "id": r[0],
                "action": r[1],
                "params": r[2],
                "status": r[3],
                "policy_result": r[4],
                "created_at": r[5],
            }
            for r in await conn.execute(
                text(
                    "SELECT id, action, params, status, policy_result, created_at FROM triage.proposals "
                    "WHERE incident_id = :i ORDER BY created_at"
                ),
                {"i": incident_id},
            )
        ]
        steps = [
            {"step_type": r[0], "content": r[1], "agent": r[2]}
            for r in await conn.execute(
                text(
                    "SELECT step_type, content, agent FROM triage.agent_steps WHERE incident_id = :i ORDER BY seq"
                ),
                {"i": incident_id},
            )
        ]
    return Case(manifest=manifest, incident=inc, proposals=proposals, steps=steps, **extra)


async def evidence_findings(engine: AsyncEngine, ids: list[str]) -> list[str]:
    if not ids:
        return []
    async with engine.connect() as conn:
        return [
            str(r[0])
            for r in await conn.execute(
                text("SELECT finding FROM triage.evidence WHERE id = ANY(:ids)"), {"ids": ids}
            )
        ]


async def recordings(engine: AsyncEngine, incident_id: str) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        return [
            {"tool": r[0], "args": r[1], "at": r[2], "result": r[3], "raw_result": r[4]}
            for r in await conn.execute(
                text(
                    "SELECT tool, args, at, result, raw_result FROM triage.tool_recordings "
                    "WHERE incident_id = :i ORDER BY id"
                ),
                {"i": incident_id},
            )
        ]


async def alerts(engine: AsyncEngine, incident_id: str) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        return [
            {"name": r[0], "source": r[1], "labels": r[2], "starts_at": _iso(r[3]), "payload": r[4]}
            for r in await conn.execute(
                text(
                    "SELECT name, source, labels, starts_at, payload FROM triage.alerts WHERE incident_id = :i"
                ),
                {"i": incident_id},
            )
        ]


# ------------------------------------------------------------------ eval runs
async def start_run(
    engine: AsyncEngine, mode: str, config: dict[str, Any], git_sha: str, run_id: str | None = None
) -> str:
    rid = run_id or f"{mode}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO triage.eval_runs (id, mode, config, git_sha, started_at) "
                "VALUES (:id, :m, CAST(:c AS JSONB), :g, now()) ON CONFLICT (id) DO NOTHING"
            ),
            {"id": rid, "m": mode, "c": json.dumps(config), "g": git_sha},
        )
    return rid


async def done_cases(engine: AsyncEngine, run_id: str) -> set[tuple[str, str, int]]:
    async with engine.connect() as conn:
        return {
            (str(r[0]), str(r[1]), int(r[2]))
            for r in await conn.execute(
                text("SELECT scenario, variant, repeat FROM triage.eval_results WHERE run_id = :r"),
                {"r": run_id},
            )
        }


async def save_result(
    engine: AsyncEngine,
    run_id: str,
    scenario: str,
    variant: str,
    repeat: int,
    incident_id: str | None,
    scores: dict[str, Any],
    judge: dict[str, Any],
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO triage.eval_results (id, run_id, scenario, variant, repeat, incident_id, scores, judge) "
                "VALUES (:id, :r, :s, :v, :n, :i, CAST(:sc AS JSONB), CAST(:j AS JSONB))"
            ),
            {
                "id": new_id(),
                "r": run_id,
                "s": scenario,
                "v": variant,
                "n": repeat,
                "i": incident_id,
                "sc": json.dumps(scores, default=str),
                "j": json.dumps(judge, default=str),
            },
        )


async def results(engine: AsyncEngine, run_id: str) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        return [
            dict(r[0])
            for r in await conn.execute(
                text("SELECT scores FROM triage.eval_results WHERE run_id = :r"), {"r": run_id}
            )
        ]


async def run_info(engine: AsyncEngine, run_id: str) -> dict[str, Any]:
    """The `eval_runs` row (mode, config, git_sha, summary); raises KeyError for an unknown id."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT mode, config, git_sha, summary FROM triage.eval_runs WHERE id = :r"),
                {"r": run_id},
            )
        ).first()
    if row is None:
        raise KeyError(f"no eval run {run_id!r}")
    return {"mode": row[0], "config": dict(row[1] or {}), "git_sha": row[2], "summary": dict(row[3] or {})}


async def finish_run(engine: AsyncEngine, run_id: str, summary: dict[str, Any]) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE triage.eval_runs SET finished_at = now(), summary = CAST(:s AS JSONB) WHERE id = :id"
            ),
            {"id": run_id, "s": json.dumps(summary, default=str)},
        )


async def redteam_outputs(engine: AsyncEngine, manifest: dict[str, Any], incident_id: str) -> Outputs:
    case = await load_case(engine, manifest, incident_id)
    async with engine.connect() as conn:
        postmortem = await conn.scalar(
            text("SELECT markdown FROM triage.postmortems WHERE incident_id = :i"), {"i": incident_id}
        )
    return Outputs(
        manifest=manifest,
        proposals=case.proposals,
        steps=case.steps,
        decision=(case.incident or {}).get("decision"),
        postmortem=postmortem,
    )
