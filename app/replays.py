"""Recorded investigations for the live demo (`replays/*.json`, spec section 16).

    uv run python -m app.replays export <incident id or human id> [...] [--dir replays]
    uv run python -m app.replays load [--dir replays] [--replace]      # `make seed-replays`

- `export` writes one JSON file per incident: the incident, its alerts, hypotheses, evidence,
  agent steps (in seq order), proposals, approvals, action executions and postmortem. Every value
  except ids and hashes passes through the MCP redactor, and approvers are anonymised, so a file
  is safe to commit. Tool recordings, Slack threads and the audit log are left out.
- `load` inserts each file with `is_replay_seed = true`, so it appears on `/replays` and plays back
  from its recorded timestamps. Human ids get an `R-` prefix and alert fingerprints and
  idempotency keys a `replay:` prefix, so seeds never collide with live incidents. Loading is
  idempotent (an incident that already exists is skipped); `--replace` deletes and reloads seeds,
  and refuses to touch an incident that is not a replay seed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.common.db import database_url, make_engine, system_scope
from app.mcp.redact import redact

REPLAYS = Path(__file__).resolve().parents[1] / "replays"
FORMAT = 1
REPLAY_APPROVER = "replay-approver"
HUMAN_PREFIX = "R-"
KEY_PREFIX = "replay:"
# Identifiers and digests: copied verbatim (the redactor would leave most alone anyway).
VERBATIM = frozenset(
    {
        "id",
        "incident_id",
        "proposal_id",
        "hash",
        "proposal_hash",
        "idempotency_key",
        "evidence_ids",
        "trace_id",
    }
)


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[str, ...]
    timestamps: frozenset[str] = frozenset()
    jsons: frozenset[str] = frozenset()
    # How to select the incident's rows; `:i` is the incident id.
    where: str = "incident_id = :i"
    order: str = "id"


def _t(*names: str) -> frozenset[str]:
    return frozenset(names)


INCIDENT = Table(
    "incidents",
    (
        "id",
        "human_id",
        "title",
        "severity",
        "status",
        "service",
        "opened_at",
        "diagnosed_at",
        "resolved_at",
        "triage_version",
        "agent_mode",
        "prompt_versions",
        "tokens_used",
        "cost_usd",
        "decision",
    ),
    _t("opened_at", "diagnosed_at", "resolved_at"),
    _t("prompt_versions", "decision"),
    where="id = :i",
)
CHILDREN: tuple[Table, ...] = (
    Table(
        "alerts",
        ("id", "source", "fingerprint", "name", "labels", "starts_at", "payload", "received_at", "stale"),
        _t("starts_at", "received_at"),
        _t("labels", "payload"),
    ),
    Table(
        "hypotheses",
        ("id", "statement", "category", "status", "confidence", "round", "evidence_ids", "updated_at"),
        _t("updated_at"),
    ),
    Table(
        "evidence",
        (
            "id",
            "source",
            "tool",
            "query",
            "finding",
            "summary",
            "full_result",
            "link",
            "window_start",
            "window_end",
            "suspicious",
            "created_at",
        ),
        _t("window_start", "window_end", "created_at"),
        _t("summary", "full_result"),
    ),
    Table(
        "agent_steps",
        ("id", "agent", "step_type", "content", "tokens", "latency_ms", "trace_id", "at"),
        _t("at"),
        _t("content"),
        order="seq",
    ),
    Table(
        "proposals",
        (
            "id",
            "action",
            "params",
            "hash",
            "risk",
            "rationale",
            "undo",
            "policy_result",
            "status",
            "created_at",
            "expires_at",
        ),
        _t("created_at", "expires_at"),
        _t("params", "undo", "policy_result"),
    ),
    Table(
        "approvals",
        ("id", "proposal_id", "channel", "decision", "reason", "proposal_hash", "decided_at"),
        _t("decided_at"),
        where="proposal_id IN (SELECT id FROM triage.proposals WHERE incident_id = :i)",
    ),
    Table(
        "action_executions",
        ("id", "proposal_id", "idempotency_key", "dry_run", "result", "status", "started_at", "finished_at"),
        _t("started_at", "finished_at"),
        _t("result"),
        where="proposal_id IN (SELECT id FROM triage.proposals WHERE incident_id = :i)",
    ),
    Table("postmortems", ("id", "markdown", "reviewed_at", "updated_at"), _t("reviewed_at", "updated_at")),
)
TABLES = {t.name: t for t in (INCIDENT, *CHILDREN)}


# ---------------------------------------------------------------- export (pure parts)


def to_json_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def scrub(row: dict[str, Any]) -> dict[str, Any]:
    """Serialise a row and redact everything but identifiers."""
    out: dict[str, Any] = {}
    for key, value in row.items():
        v = to_json_value(value)
        out[key] = v if key in VERBATIM else redact(v)
    return out


def anonymise_step(step: dict[str, Any]) -> dict[str, Any]:
    """Approval steps name the approver; seeds say only that someone approved."""
    content = step.get("content")
    if step.get("step_type") == "approval" and isinstance(content, dict) and "by" in content:
        return {**step, "content": {**content, "by": "on-call approver"}}
    return step


def file_name(human_id: str) -> str:
    return re.sub(r"[^a-z0-9\-]+", "-", human_id.lower()).strip("-") + ".json"


async def _rows(conn: AsyncConnection, table: Table, incident_id: str) -> list[dict[str, Any]]:
    result = await conn.execute(
        text(
            f"SELECT {', '.join(table.columns)} FROM triage.{table.name} WHERE {table.where} ORDER BY {table.order}"
        ),
        {"i": incident_id},
    )
    return [dict(r._mapping) for r in result]  # pyright: ignore[reportPrivateUsage]


async def export_incident(engine: AsyncEngine, ref: str) -> dict[str, Any]:
    async with engine.connect() as conn:
        await system_scope(conn)
        incident_id = await conn.scalar(
            text("SELECT id FROM triage.incidents WHERE id = :r OR human_id = :r"), {"r": ref}
        )
        if incident_id is None:
            raise SystemExit(f"no incident {ref!r}")
        incident = (await _rows(conn, INCIDENT, str(incident_id)))[0]
        children = {t.name: await _rows(conn, t, str(incident_id)) for t in CHILDREN}
    children["agent_steps"] = [anonymise_step(s) for s in children["agent_steps"]]
    return {
        "format": FORMAT,
        "incident": scrub(incident),
        **{name: [scrub(r) for r in rows] for name, rows in children.items()},
    }


# ---------------------------------------------------------------- load (pure parts)


def prepare(table: Table, row: dict[str, Any]) -> dict[str, Any]:
    """Turn a JSON row back into bind parameters for `table`."""
    out: dict[str, Any] = {}
    for col in table.columns:
        value = row.get(col)
        if col in table.timestamps and isinstance(value, str):
            value = datetime.fromisoformat(value)
        elif col in table.jsons:
            value = None if value is None else json.dumps(value)
        elif col == "cost_usd" and value is not None:
            value = Decimal(str(value))
        out[col] = value
    return out


def seeded(seed: dict[str, Any]) -> dict[str, Any]:
    """Apply the seed prefixes so a replay never collides with a live incident."""
    inc = dict(seed["incident"])
    if not str(inc["human_id"]).startswith(HUMAN_PREFIX):
        inc["human_id"] = HUMAN_PREFIX + str(inc["human_id"])

    def prefixed(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
        return [
            {**r, key: r[key] if str(r[key]).startswith(KEY_PREFIX) else KEY_PREFIX + str(r[key])}
            for r in rows
        ]

    return {
        **seed,
        "incident": inc,
        "alerts": prefixed(seed.get("alerts", []), "fingerprint"),
        "action_executions": prefixed(seed.get("action_executions", []), "idempotency_key"),
    }


def _insert_sql(table: Table, extra: tuple[str, ...]) -> str:
    cols = (*table.columns, *extra)
    values = [f"CAST(:{c} AS JSONB)" if c in table.jsons else f":{c}" for c in cols]
    return f"INSERT INTO triage.{table.name} ({', '.join(cols)}) VALUES ({', '.join(values)})"


async def _approver(conn: AsyncConnection) -> str:
    from app.common.ids import new_id

    await conn.execute(
        text(
            "INSERT INTO triage.users (id, github_login, role) VALUES (:id, :login, 'viewer') "
            "ON CONFLICT (github_login) DO NOTHING"
        ),
        {"id": new_id(), "login": REPLAY_APPROVER},
    )
    user_id = await conn.scalar(
        text("SELECT id FROM triage.users WHERE github_login = :l"), {"l": REPLAY_APPROVER}
    )
    return str(user_id)


# Columns a seed row does not carry: the incident id, and the anonymised approver.
EXTRA_COLUMNS: dict[str, tuple[str, ...]] = {
    "approvals": ("user_id",),
    "action_executions": (),
    "postmortems": ("incident_id", "reviewed_by"),
}

DELETE_ORDER = (
    "DELETE FROM triage.action_executions WHERE proposal_id IN (SELECT id FROM triage.proposals WHERE incident_id = :i)",
    "DELETE FROM triage.approvals WHERE proposal_id IN (SELECT id FROM triage.proposals WHERE incident_id = :i)",
    "DELETE FROM triage.proposals WHERE incident_id = :i",
    "DELETE FROM triage.agent_steps WHERE incident_id = :i",
    "DELETE FROM triage.evidence WHERE incident_id = :i",
    "DELETE FROM triage.hypotheses WHERE incident_id = :i",
    "DELETE FROM triage.postmortems WHERE incident_id = :i",
    "DELETE FROM triage.alerts WHERE incident_id = :i",
    "DELETE FROM triage.slack_threads WHERE incident_id = :i",
    "DELETE FROM triage.incidents WHERE id = :i",
)


async def load_seed(conn: AsyncConnection, seed: dict[str, Any], *, replace: bool) -> str:
    """Insert one seed; returns "loaded", "skipped" or "replaced"."""
    if seed.get("format") != FORMAT:
        raise ValueError(f"unsupported replay format {seed.get('format')!r}")
    seed = seeded(seed)
    incident_id = str(seed["incident"]["id"])
    existing = (
        await conn.execute(
            text("SELECT is_replay_seed FROM triage.incidents WHERE id = :i"), {"i": incident_id}
        )
    ).first()
    outcome = "loaded"
    if existing is not None:
        if not replace:
            return "skipped"
        if not existing[0]:
            raise ValueError(f"{incident_id} is a live incident, not a replay seed; refusing to replace it")
        for sql in DELETE_ORDER:
            await conn.execute(text(sql), {"i": incident_id})
        outcome = "replaced"

    await conn.execute(
        text(_insert_sql(INCIDENT, ("is_replay_seed",))),
        {**prepare(INCIDENT, seed["incident"]), "is_replay_seed": True},
    )
    approver: str | None = None
    for table in CHILDREN:
        extra = EXTRA_COLUMNS.get(table.name, ("incident_id",))
        for row in seed.get(table.name, []):
            params = prepare(table, row)
            if "incident_id" in extra:
                params["incident_id"] = incident_id
            if "user_id" in extra:
                approver = approver or await _approver(conn)
                params["user_id"] = approver
            if "reviewed_by" in extra:
                if row.get("reviewed_at"):
                    approver = approver or await _approver(conn)
                    params["reviewed_by"] = approver
                else:
                    params["reviewed_by"] = None
            await conn.execute(text(_insert_sql(table, extra)), params)
    return outcome


def read_seeds(directory: Path) -> dict[str, dict[str, Any]]:
    return {p.name: json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))}


async def load_seeds(
    engine: AsyncEngine, seeds: dict[str, dict[str, Any]], *, replace: bool
) -> dict[str, str]:
    """One transaction per seed, so a bad file leaves the others loaded."""
    results: dict[str, str] = {}
    for name, seed in seeds.items():
        async with engine.begin() as conn:
            await system_scope(conn)
            results[name] = await load_seed(conn, seed, replace=replace)
    return results


def main(argv: list[str] | None = None) -> None:
    from app.common.settings import DatabaseSettings

    p = argparse.ArgumentParser(prog="app.replays")
    sub = p.add_subparsers(dest="cmd", required=True)
    exp = sub.add_parser("export", help="write incidents to replays/<human id>.json")
    exp.add_argument("incidents", nargs="+")
    exp.add_argument("--dir", type=Path, default=REPLAYS)
    load = sub.add_parser("load", help="insert replays/*.json as replay seeds")
    load.add_argument("--dir", type=Path, default=REPLAYS)
    load.add_argument("--replace", action="store_true")
    args = p.parse_args(argv)

    seeds: dict[str, dict[str, Any]] = {}
    if args.cmd == "load":
        if not args.dir.is_dir():
            raise SystemExit(f"no replay directory {args.dir}")
        seeds = read_seeds(args.dir)

    async def go() -> None:
        engine = make_engine(database_url(DatabaseSettings()))
        try:
            if args.cmd == "export":
                args.dir.mkdir(parents=True, exist_ok=True)
                for ref in args.incidents:
                    seed = await export_incident(engine, ref)
                    out = args.dir / file_name(str(seed["incident"]["human_id"]))
                    out.write_text(json.dumps(seed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                    print(f"{ref}: {out} ({len(seed['agent_steps'])} steps)")
            else:
                results = await load_seeds(engine, seeds, replace=args.replace)
                for name, outcome in results.items():
                    print(f"{name}: {outcome}")
                if not results:
                    print(
                        f"no replays in {args.dir}; export some with `python -m app.replays export <incident>`"
                    )
        finally:
            await engine.dispose()

    asyncio.run(go())


if __name__ == "__main__":
    main()
