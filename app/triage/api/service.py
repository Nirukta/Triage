# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""Triage data access (spec sections 6 and 7)."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.common.errors import BadRequest, NotFound
from app.common.ids import new_id
from app.mcp.redact import redact_text

ACTIVE_STATUSES = ("queued", "investigating", "awaiting_approval", "remediating", "verifying")
FINAL_STATUSES = ("resolved", "inconclusive", "closed")
INCIDENT_COLUMNS = (
    "id, human_id, title, severity, status, service, opened_at, diagnosed_at, resolved_at, triage_version, "
    "agent_mode, prompt_versions, tokens_used, cost_usd, decision, eval_run_id, is_replay_seed"
)
PAGE_SIZE = 50


def _iso(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


def incident_row(row: Any) -> dict[str, Any]:
    m = row._asdict()  # pyright: ignore[reportPrivateUsage] - documented Row API
    decision = m["decision"]
    ranked = (decision or {}).get("ranked") or []
    ttd = (m["diagnosed_at"] - m["opened_at"]).total_seconds() if m["diagnosed_at"] else None
    return {
        "id": m["id"],
        "human_id": m["human_id"],
        "title": m["title"],
        "severity": m["severity"],
        "status": m["status"],
        "service": m["service"],
        "opened_at": _iso(m["opened_at"]),
        "diagnosed_at": _iso(m["diagnosed_at"]),
        "resolved_at": _iso(m["resolved_at"]),
        "triage_version": m["triage_version"],
        "agent_mode": m["agent_mode"],
        "prompt_versions": m["prompt_versions"] or {},
        "tokens_used": int(m["tokens_used"]),
        "cost_usd": float(m["cost_usd"]),
        "decision": decision,
        "top_root_cause": ranked[0]["statement"] if ranked else None,
        "ttd_s": ttd,
        "eval_run_id": m["eval_run_id"],
        "is_replay_seed": bool(m["is_replay_seed"]),
    }


# ---------------------------------------------------------------- incidents


async def create_incident(
    conn: AsyncConnection,
    *,
    title: str,
    severity: str,
    service: str | None,
    triage_version: str,
    agent_mode: str,
    prompt_versions: dict[str, Any],
    eval_run_id: str | None = None,
    opened_at: datetime | None = None,
) -> dict[str, Any]:
    number = int(await conn.scalar(text("SELECT nextval('triage.incident_number')")) or 0)
    row = (
        await conn.execute(
            text(
                "INSERT INTO triage.incidents (id, human_id, title, severity, status, service, opened_at, "
                "triage_version, agent_mode, prompt_versions, eval_run_id) VALUES (:id, :hid, :title, :sev, 'queued', "
                f":service, :opened, :version, :mode, CAST(:pv AS JSONB), :run) RETURNING {INCIDENT_COLUMNS}"
            ),
            {
                "id": new_id(),
                "hid": f"INC-{number}",
                "title": title[:200],
                "sev": severity,
                "service": service,
                "opened": opened_at or datetime.now(UTC),
                "version": triage_version,
                "mode": agent_mode,
                "pv": json.dumps(prompt_versions),
                "run": eval_run_id,
            },
        )
    ).one()
    return incident_row(row)


async def get_incident(conn: AsyncConnection, incident_id: str) -> dict[str, Any]:
    row = (
        await conn.execute(
            text(f"SELECT {INCIDENT_COLUMNS} FROM triage.incidents WHERE id = :id OR human_id = :id"),
            {"id": incident_id},
        )
    ).first()
    if row is None:
        raise NotFound("Incident not found", {"id": incident_id})
    return incident_row(row)


async def set_incident_status(conn: AsyncConnection, incident_id: str, status: str) -> None:
    extra = ""
    if status in ("resolved", "inconclusive", "closed"):
        extra = ", resolved_at = COALESCE(resolved_at, now())"
    await conn.execute(
        text(f"UPDATE triage.incidents SET status = :s{extra} WHERE id = :id"),
        {"s": status, "id": incident_id},
    )


async def add_usage(conn: AsyncConnection, incident_id: str, tokens: int, cost_usd: float) -> None:
    await conn.execute(
        text(
            "UPDATE triage.incidents SET tokens_used = tokens_used + :t, cost_usd = cost_usd + :c WHERE id = :id"
        ),
        {"t": tokens, "c": cost_usd, "id": incident_id},
    )


async def store_decision(conn: AsyncConnection, incident_id: str, decision: dict[str, Any]) -> None:
    await conn.execute(
        text(
            "UPDATE triage.incidents SET decision = CAST(:d AS JSONB), diagnosed_at = COALESCE(diagnosed_at, now()) "
            "WHERE id = :id"
        ),
        {"d": json.dumps(decision, default=str), "id": incident_id},
    )


def encode_cursor(opened_at: str, incident_id: str) -> str:
    return base64.urlsafe_b64encode(f"{opened_at}|{incident_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        stamp, incident_id = raw.split("|", 1)
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")), incident_id
    except (ValueError, UnicodeDecodeError) as exc:
        raise BadRequest("Invalid cursor") from exc


async def list_incidents(
    conn: AsyncConnection,
    *,
    status: str | None = None,
    severity: str | None = None,
    service: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    cursor: str | None = None,
    replay_only: bool = False,
    limit: int = PAGE_SIZE,
) -> dict[str, Any]:
    after = decode_cursor(cursor) if cursor else None
    rows = (
        await conn.execute(
            text(
                f"SELECT {INCIDENT_COLUMNS} FROM triage.incidents WHERE "
                "(CAST(:status AS TEXT) IS NULL OR status = :status) "
                "AND (CAST(:severity AS TEXT) IS NULL OR severity = :severity) "
                "AND (CAST(:service AS TEXT) IS NULL OR service = :service) "
                "AND (CAST(:start AS TIMESTAMPTZ) IS NULL OR opened_at >= :start) "
                "AND (CAST(:end AS TIMESTAMPTZ) IS NULL OR opened_at <= :end) "
                "AND (NOT :replay OR is_replay_seed) "
                "AND (CAST(:after_at AS TIMESTAMPTZ) IS NULL OR (opened_at, id) < (:after_at, :after_id)) "
                "ORDER BY opened_at DESC, id DESC LIMIT :limit"
            ),
            {
                "status": status,
                "severity": severity,
                "service": service,
                "start": start,
                "end": end,
                "replay": replay_only,
                "after_at": after[0] if after else None,
                "after_id": after[1] if after else "",
                "limit": limit + 1,
            },
        )
    ).all()
    items = [incident_row(r) for r in rows[:limit]]
    next_cursor = (
        encode_cursor(str(items[-1]["opened_at"]), str(items[-1]["id"]))
        if len(rows) > limit and items
        else None
    )
    return {"items": items, "next_cursor": next_cursor}


async def open_incidents(conn: AsyncConnection, since: datetime) -> list[dict[str, Any]]:
    """Active incidents opened since `since`, with the alert names and services they hold."""
    rows = (
        await conn.execute(
            text(
                """
                SELECT i.id, i.service, i.opened_at, COALESCE(array_agg(DISTINCT a.name)
                       FILTER (WHERE a.name IS NOT NULL), '{}'), i.status
                FROM triage.incidents i LEFT JOIN triage.alerts a ON a.incident_id = i.id
                WHERE i.status = ANY(:active) AND i.opened_at >= :since AND i.eval_run_id IS NULL
                GROUP BY i.id ORDER BY i.opened_at DESC
                """
            ),
            {"active": list(ACTIVE_STATUSES), "since": since},
        )
    ).all()
    return [
        {"id": r[0], "service": r[1], "opened_at": r[2], "alert_names": list(r[3]), "status": r[4]}
        for r in rows
    ]


async def incidents_opened_since(conn: AsyncConnection, since: datetime) -> int:
    return int(
        await conn.scalar(text("SELECT count(*) FROM triage.incidents WHERE opened_at >= :s"), {"s": since})
        or 0
    )


# ---------------------------------------------------------------- detail


async def incident_detail(conn: AsyncConnection, incident_id: str) -> dict[str, Any]:
    incident = await get_incident(conn, incident_id)
    iid = incident["id"]
    hyps = (
        await conn.execute(
            text(
                "SELECT id, statement, category, status, confidence, round, evidence_ids, updated_at "
                "FROM triage.hypotheses WHERE incident_id = :id ORDER BY confidence DESC"
            ),
            {"id": iid},
        )
    ).all()
    evidence = (
        await conn.execute(
            text(
                "SELECT id, source, tool, query, finding, link, window_start, window_end, suspicious, created_at, summary "
                "FROM triage.evidence WHERE incident_id = :id ORDER BY created_at"
            ),
            {"id": iid},
        )
    ).all()
    proposals = (
        await conn.execute(
            text(
                "SELECT id, action, params, hash, risk, rationale, undo, policy_result, status, created_at, expires_at "
                "FROM triage.proposals WHERE incident_id = :id ORDER BY created_at"
            ),
            {"id": iid},
        )
    ).all()
    approvals = (
        await conn.execute(
            text(
                "SELECT a.id, a.proposal_id, u.github_login, a.channel, a.decision, a.reason, a.decided_at "
                "FROM triage.approvals a JOIN triage.users u ON u.id = a.user_id "
                "JOIN triage.proposals p ON p.id = a.proposal_id WHERE p.incident_id = :id ORDER BY a.decided_at"
            ),
            {"id": iid},
        )
    ).all()
    executions = (
        await conn.execute(
            text(
                "SELECT e.id, e.proposal_id, e.dry_run, e.result, e.status, e.started_at, e.finished_at "
                "FROM triage.action_executions e JOIN triage.proposals p ON p.id = e.proposal_id "
                "WHERE p.incident_id = :id ORDER BY e.started_at"
            ),
            {"id": iid},
        )
    ).all()
    alerts = (
        await conn.execute(
            text(
                "SELECT id, source, name, labels, starts_at, stale FROM triage.alerts WHERE incident_id = :id "
                "ORDER BY starts_at"
            ),
            {"id": iid},
        )
    ).all()
    has_postmortem = bool(
        await conn.scalar(text("SELECT 1 FROM triage.postmortems WHERE incident_id = :id"), {"id": iid})
    )
    return {
        **incident,
        "alerts": [
            {"id": a[0], "source": a[1], "name": a[2], "labels": a[3], "starts_at": _iso(a[4]), "stale": a[5]}
            for a in alerts
        ],
        "hypotheses": [
            {
                "id": h[0],
                "statement": h[1],
                "category": h[2],
                "status": h[3],
                "confidence": float(h[4]),
                "round": h[5],
                "evidence_ids": list(h[6]),
                "updated_at": _iso(h[7]),
            }
            for h in hyps
        ],
        "evidence": [
            {
                "id": e[0],
                "source": e[1],
                "tool": e[2],
                "query": e[3],
                "finding": e[4],
                "link": e[5],
                "window": [_iso(e[6]), _iso(e[7])] if e[6] else None,
                "suspicious": e[8],
                "created_at": _iso(e[9]),
                "summary": e[10],
            }
            for e in evidence
        ],
        "proposals": [public_proposal(p._asdict()) for p in proposals],  # pyright: ignore[reportPrivateUsage]
        "approvals": [
            {
                "id": a[0],
                "proposal_id": a[1],
                "user": a[2],
                "channel": a[3],
                "decision": a[4],
                "reason": a[5],
                "decided_at": _iso(a[6]),
            }
            for a in approvals
        ],
        "executions": [
            {
                "id": x[0],
                "proposal_id": x[1],
                "dry_run": x[2],
                "result": x[3],
                "status": x[4],
                "started_at": _iso(x[5]),
                "finished_at": _iso(x[6]),
            }
            for x in executions
        ],
        "has_postmortem": has_postmortem,
    }


def public_proposal(m: Any) -> dict[str, Any]:
    """A proposal without policy internals (section 6: SSE `proposal` events)."""
    policy = m["policy_result"] or {}
    return {
        "id": m["id"],
        "action": m["action"],
        "params": m["params"],
        "hash": m["hash"],
        "hash_short": str(m["hash"])[:8],
        "risk": m["risk"],
        "rationale": m["rationale"],
        "undo": m["undo"],
        "policy": {"allowed": bool(policy.get("allowed")), "reasons": list(policy.get("reasons") or [])},
        "status": m["status"],
        "created_at": _iso(m["created_at"]),
        "expires_at": _iso(m["expires_at"]),
    }


async def get_evidence(conn: AsyncConnection, evidence_id: str) -> dict[str, Any]:
    row = (
        await conn.execute(
            text(
                "SELECT id, incident_id, source, tool, query, finding, summary, full_result, link, window_start, "
                "window_end, suspicious, created_at FROM triage.evidence WHERE id = :id"
            ),
            {"id": evidence_id},
        )
    ).first()
    if row is None:
        raise NotFound("Evidence not found", {"id": evidence_id})
    m = row._asdict()  # pyright: ignore[reportPrivateUsage] - documented Row API
    return {
        "id": m["id"],
        "incident_id": m["incident_id"],
        "source": m["source"],
        "tool": m["tool"],
        "query": m["query"],
        "finding": m["finding"],
        "summary": m["summary"],
        "full_result": m["full_result"],
        "link": m["link"],
        "window": [_iso(m["window_start"]), _iso(m["window_end"])] if m["window_start"] else None,
        "suspicious": m["suspicious"],
        "created_at": _iso(m["created_at"]),
    }


# ---------------------------------------------------------------- hypotheses


async def upsert_hypotheses(
    conn: AsyncConnection, incident_id: str, round_no: int, hypotheses: list[dict[str, Any]]
) -> None:
    for h in hypotheses:
        await conn.execute(
            text(
                "INSERT INTO triage.hypotheses (id, incident_id, statement, category, status, confidence, round, "
                "evidence_ids) VALUES (:id, :iid, :st, :cat, :status, :conf, :round, :ev) "
                "ON CONFLICT (id) DO UPDATE SET statement = :st, category = :cat, status = :status, confidence = :conf, "
                "round = :round, evidence_ids = :ev, updated_at = now()"
            ),
            {
                "id": f"{incident_id}:{h['id']}",
                "iid": incident_id,
                "st": h["statement"],
                "cat": h["category"],
                "status": h["status"],
                "conf": float(h["confidence"]),
                "round": round_no,
                "ev": list(h.get("evidence_ids") or []),
            },
        )


# ---------------------------------------------------------------- postmortems and audit


async def get_postmortem(conn: AsyncConnection, incident_id: str) -> dict[str, Any]:
    incident = await get_incident(conn, incident_id)
    row = (
        await conn.execute(
            text(
                "SELECT p.markdown, u.github_login, p.reviewed_at, p.updated_at FROM triage.postmortems p "
                "LEFT JOIN triage.users u ON u.id = p.reviewed_by WHERE p.incident_id = :id"
            ),
            {"id": incident["id"]},
        )
    ).first()
    if row is None:
        raise NotFound("No postmortem yet", {"incident_id": incident["id"]})
    return {
        "incident_id": incident["id"],
        "markdown": row[0],
        "reviewed_by": row[1],
        "reviewed_at": _iso(row[2]),
        "updated_at": _iso(row[3]),
    }


async def save_postmortem(conn: AsyncConnection, incident_id: str, markdown: str) -> None:
    await conn.execute(
        text(
            "INSERT INTO triage.postmortems (id, incident_id, markdown) VALUES (:id, :iid, :md) "
            "ON CONFLICT (incident_id) DO UPDATE SET markdown = :md, updated_at = now()"
        ),
        {"id": new_id(), "iid": incident_id, "md": redact_text(markdown, user_content=False)},
    )


async def audit(
    conn: AsyncConnection, actor: str, action: str, target: str | None, details: dict[str, Any]
) -> None:
    await conn.execute(
        text(
            "INSERT INTO triage.audit_log (actor, action, target, details) VALUES (:a, :act, :t, CAST(:d AS JSONB))"
        ),
        {"a": actor, "act": action, "t": target, "d": json.dumps(details, default=str)},
    )


# ---------------------------------------------------------------- stats


async def stats_overview(conn: AsyncConnection, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    since = now - timedelta(days=7)
    row = (
        await conn.execute(
            text(
                """
                SELECT count(*) FILTER (WHERE status = ANY(:active)),
                       avg(EXTRACT(EPOCH FROM diagnosed_at - opened_at)) FILTER (WHERE opened_at >= :since),
                       avg(EXTRACT(EPOCH FROM resolved_at - opened_at))
                         FILTER (WHERE opened_at >= :since AND status = 'resolved'),
                       COALESCE(sum(cost_usd) FILTER (WHERE opened_at >= :since), 0),
                       count(*) FILTER (WHERE opened_at >= :since)
                FROM triage.incidents WHERE eval_run_id IS NULL
                """
            ),
            {"active": list(ACTIVE_STATUSES), "since": since},
        )
    ).one()
    latest = (
        await conn.execute(
            text(
                "SELECT id, summary, finished_at FROM triage.eval_runs WHERE finished_at IS NOT NULL "
                "AND summary -> 'overall' -> 'top1' IS NOT NULL ORDER BY finished_at DESC LIMIT 1"
            )
        )
    ).first()
    top1 = None
    if latest is not None and latest[1]:
        top1 = (latest[1].get("overall") or {}).get("top1", {}).get("mean")
    return {
        "open_incidents": int(row[0] or 0),
        "mttd_s": float(row[1]) if row[1] is not None else None,
        "mttr_s": float(row[2]) if row[2] is not None else None,
        "cost_usd_7d": float(row[3] or 0),
        "incidents_7d": int(row[4] or 0),
        "latest_eval": {"run_id": latest[0], "top1": top1, "finished_at": _iso(latest[2])}
        if latest
        else None,
    }
