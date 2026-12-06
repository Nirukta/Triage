"""Quota plan for the full live benchmark (spec, full-evaluation milestone): LLM requests per case,
measured from earlier runs, times the number of cases, against each alias's daily request budget.

    uv run python -m eval.quota --cases 48 [--days 30] [--per-case triage-strong=40,triage-fast=60,judge=3]

Measurement: on every day that has scored eval cases, the per-alias request counters in
`public.llm_budget` are summed and divided by the number of cases scored that day. Only the
Triage aliases are counted (loadgen uses `quill-chat`), so the estimate is close as long as few
real incidents ran on the same days. `--per-case` replaces the measurement (for a first plan).
Budgets come from `LLM_DAILY_REQUEST_BUDGETS`; an alias without a budget is unlimited.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

ALIASES = ("triage-strong", "triage-fast", "judge")
HEADROOM = 0.8  # plan to use at most 80% of a daily budget; loadgen and demo traffic need the rest


def plan(
    per_case: Mapping[str, float],
    cases: int,
    budgets: Mapping[str, int],
    headroom: float = HEADROOM,
) -> dict[str, Any]:
    """Requests per alias for `cases` cases, cases per day under each budget, and days needed."""
    rows: list[dict[str, Any]] = []
    for alias in sorted(per_case):
        each = float(per_case[alias])
        total = each * cases
        budget = budgets.get(alias)
        usable = math.floor(budget * headroom) if budget else None
        per_day = math.floor(usable / each) if usable is not None and each > 0 else None
        rows.append(
            {
                "alias": alias,
                "requests_per_case": round(each, 2),
                "total_requests": math.ceil(total),
                "daily_budget": budget,
                "cases_per_day": per_day,
                "days": (math.ceil(cases / per_day) if per_day else (None if per_day == 0 else 1)),
            }
        )
    limits = [r for r in rows if r["cases_per_day"] is not None]
    binding = min(limits, key=lambda r: r["cases_per_day"]) if limits else None
    blocked = [r["alias"] for r in rows if r["cases_per_day"] == 0]
    days = max((r["days"] or 0 for r in rows), default=0) if not blocked else None
    return {
        "cases": cases,
        "headroom": headroom,
        "aliases": rows,
        "binding_alias": binding["alias"] if binding else None,
        "cases_per_day": binding["cases_per_day"] if binding else None,
        "days": days,
        "blocked": blocked,
    }


def markdown(p: Mapping[str, Any]) -> str:
    lines = [
        f"Quota plan for {p['cases']} cases (using at most {int(p['headroom'] * 100)}% of each daily budget):",
        "",
        "| Alias | Requests / case | Total | Daily budget | Cases / day | Days |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in p["aliases"]:
        lines.append(
            f"| {r['alias']} | {r['requests_per_case']} | {r['total_requests']} | "
            f"{r['daily_budget'] or 'unlimited'} | {r['cases_per_day'] if r['cases_per_day'] is not None else '-'} | "
            f"{r['days'] if r['days'] is not None else '-'} |"
        )
    lines.append("")
    if p["blocked"]:
        lines.append(f"Blocked: {', '.join(p['blocked'])} cannot fit even one case per day.")
    else:
        lines.append(
            f"Estimate: {p['days']} day(s); the binding alias is {p['binding_alias'] or 'none'}"
            + (f" at {p['cases_per_day']} cases per day." if p["cases_per_day"] else ".")
        )
    return "\n".join(lines)


def parse_per_case(value: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for part in (x.strip() for x in value.split(",")):
        if part:
            alias, _, n = part.partition("=")
            out[alias.strip()] = float(n)
    return out


async def measure(engine: AsyncEngine, days: int) -> dict[str, float]:
    since = (datetime.now(UTC) - timedelta(days=days)).date()
    async with engine.connect() as conn:
        cases = {
            r[0]: int(r[1])
            for r in await conn.execute(
                text(
                    "SELECT i.opened_at::date, count(*) FROM triage.eval_results e "
                    "JOIN triage.incidents i ON i.id = e.incident_id "
                    "WHERE i.opened_at::date >= :since GROUP BY 1"
                ),
                {"since": since},
            )
        }
        if not cases:
            return {}
        used: dict[str, int] = {}
        for alias, n in await conn.execute(
            text(
                "SELECT alias, sum(requests) FROM llm_budget "
                "WHERE day = ANY(:days) AND alias = ANY(:aliases) GROUP BY alias"
            ),
            {"days": list(cases), "aliases": list(ALIASES)},
        ):
            used[str(alias)] = int(n)
    total = sum(cases.values())
    return {alias: used.get(alias, 0) / total for alias in ALIASES}


async def run(cases: int, days: int, per_case: dict[str, float]) -> dict[str, Any]:
    from app.common.db import database_url, make_engine
    from app.common.settings import DatabaseSettings, LLMSettings

    budgets = LLMSettings().llm_daily_request_budgets
    if not per_case:
        engine = make_engine(database_url(DatabaseSettings()))
        try:
            per_case = await measure(engine, days)
        finally:
            await engine.dispose()
    if not per_case:
        raise SystemExit(
            "no scored eval cases in that window: pass --per-case, or run a few live cases first"
        )
    return plan(per_case, cases, budgets)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="eval.quota")
    p.add_argument("--cases", type=int, default=48)
    p.add_argument("--days", type=int, default=30, help="measurement window")
    p.add_argument("--per-case", default="", help="alias=requests,... instead of measuring")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    result = asyncio.run(run(a.cases, a.days, parse_per_case(a.per_case)))
    print(json.dumps(result, indent=2) if a.json else markdown(result))
    return 1 if result["blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
