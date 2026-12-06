# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""Evaluation harness (spec section 14), a Typer CLI:

    uv run python -m eval.harness replay --scenarios all --variants clean,noisy --agent-mode multi --knowledge on
    uv run python -m eval.harness live   --scenarios all --variants clean,noisy,compound --repeats 3 --batch 24
    uv run python -m eval.harness report --run <id>
    uv run python -m eval.harness compare --runs <baseline>,<a>,<b> --name ablations

- live: chaos inject -> wait for the incident (10 min; 20 min for S11-S13, S15) -> tag it with the
  run -> wait for the decision (10 min) -> auto-approve as benchmark-bot -> wait for verification
  (12 min) -> save a cassette from the tool recordings (needs EVAL_RECORD=true on the app) ->
  score -> chaos reset. Interrupted runs resume from the last completed case (`--run <id>`).
- replay: runs the agent graph in this process on the database in DATABASE_URL, answering tool
  calls from `eval/cassettes/` and stopping at the approval request. Actions are never executed.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import typer

from app.common.db import database_url, make_engine
from app.common.llm import LLMClient, PostgresBudgetStore, PriceTable
from app.common.settings import DatabaseSettings, LLMSettings
from eval import data
from eval import report as report_md
from eval.judge.judge import judge_grounded, judge_hypothesis
from eval.scoring import QUALITY_SCENARIOS, Case, needs_judge, ranked, score
from eval.stats import aggregate

app = typer.Typer(add_completion=False, help="Triage evaluation harness")
REPORTS = Path(__file__).resolve().parent / "reports"
CASSETTES = Path(__file__).resolve().parent / "cassettes"
REPLAY_DEFAULTS = {"agent_mode": "multi", "knowledge": True, "summarise": True, "validator": True}
ALL = [f"S{i:02d}" for i in range(1, 17)]


def git_sha() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def parse_list(value: str, universe: list[str]) -> list[str]:
    return (
        universe
        if value == "all"
        else [
            v.strip().upper() if v.strip().startswith(("s", "S")) else v.strip()
            for v in value.split(",")
            if v.strip()
        ]
    )


async def judge_case(llm: LLMClient, engine: Any, case: Case) -> dict[str, Any]:
    """Judge verdicts for hypotheses without a structured match, and groundedness checks."""
    causes = list(case.manifest["root_causes"])
    for h in needs_judge(case):
        case.judge[str(h.get("id"))] = await judge_hypothesis(llm, h, causes)
    for h in ranked(case):
        if h.get("status") == "supported":
            findings = await data.evidence_findings(engine, list(h.get("evidence_ids") or []))
            entry = case.judge.setdefault(str(h.get("id")), {})
            entry["grounded"] = await judge_grounded(llm, h, findings) if findings else False
    top = ranked(case)[:1]
    out: dict[str, Any] = {"verdicts": case.judge, "root_causes": causes}
    if top:
        tid = str(top[0].get("id"))
        out["top1_verdict"] = (case.judge.get(tid) or {}).get("verdict") or (
            "correct" if score(case)["top1"] >= 1 else "wrong"
        )
    return out


# ------------------------------------------------------------------ live
async def claim_incident(engine: Any, run_id: str, since: datetime) -> str | None:
    """The first untagged incident opened since `since`, tagged with the eval run."""
    from sqlalchemy import text

    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT id FROM triage.incidents WHERE opened_at >= :t AND eval_run_id IS NULL "
                    "ORDER BY opened_at LIMIT 1"
                ),
                {"t": since},
            )
        ).first()
        if row is None:
            return None
        await conn.execute(
            text("UPDATE triage.incidents SET eval_run_id = :r WHERE id = :i"), {"r": run_id, "i": row[0]}
        )
        return str(row[0])


async def wait_decided(engine: Any, incident_id: str, timeout_s: float = 600) -> None:
    async def decided() -> bool:
        async with engine.connect() as conn:
            inc = await data.incident(conn, incident_id)
        return inc["status"] not in data.ACTIVE

    await wait_for(decided, timeout_s)


async def save_cassette(engine: Any, manifest: Any, incident_id: str, path: Path, **extra: Any) -> bool:
    from eval.recorder.cassette import Cassette

    rows = await data.recordings(engine, incident_id)
    if not rows:
        return False
    async with engine.connect() as conn:
        inc = await data.incident(conn, incident_id)
    meta = {
        "manifest": json.loads(manifest.model_dump_json()),
        "title": inc["title"],
        "severity": inc["severity"],
        "service": inc["service"],
        "alerts": await data.alerts(engine, incident_id),
        "opened_offset_s": (datetime.fromisoformat(inc["opened_at"]) - manifest.injected_at).total_seconds(),
        **extra,
    }
    Cassette.from_recordings(meta, rows, manifest.injected_at).save(path)
    return True


async def wait_for(check: Any, timeout_s: float, poll_s: float = 10) -> Any:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        found = await check()
        if found or loop.time() >= deadline:
            return found
        await asyncio.sleep(poll_s)


async def live_case(
    engine: Any, llm: LLMClient, run_id: str, scenario: str, variant: str, repeat: int
) -> None:
    from sqlalchemy import text

    from app.triage.approvals import BENCHMARK_BOT, Approvals
    from app.triage.events import Broadcaster, StepEmitter
    from chaos import runner as chaos_runner
    from chaos.context import ChaosContext
    from chaos.reset import reset
    from chaos.settings import ChaosSettings
    from eval.recorder.cassette import cassette_path

    ctx = ChaosContext.build(ChaosSettings())
    try:
        manifest = await chaos_runner.inject(ctx, scenario, variant, check=False)  # type: ignore[arg-type]
        injected = manifest.injected_at
        detect_timeout = 1200 if scenario in QUALITY_SCENARIOS else 600
        incident_id = await wait_for(lambda: claim_incident(engine, run_id, injected), detect_timeout)
        approval_wait = 0.0
        if incident_id:
            await wait_decided(engine, incident_id)
            async with engine.connect() as conn:
                pending = (
                    await conn.execute(
                        text(
                            "SELECT id, hash, created_at FROM triage.proposals WHERE incident_id = :i "
                            "AND status = 'awaiting_approval' ORDER BY created_at LIMIT 1"
                        ),
                        {"i": incident_id},
                    )
                ).first()
                bot = await conn.scalar(
                    text("SELECT id FROM triage.users WHERE github_login = :l"), {"l": BENCHMARK_BOT}
                )
            if pending is not None and bot is not None:
                approvals = Approvals(engine, StepEmitter(engine, Broadcaster()), env="prod")
                await approvals.decide(
                    incident_id=incident_id,
                    proposal_id=str(pending[0]),
                    proposal_hash=str(pending[1]),
                    user_id=str(bot),
                    channel="benchmark",
                    decision="approve",
                    reason=None,
                )
                approval_wait = (datetime.now(UTC) - pending[2]).total_seconds()

            async def finished() -> bool:
                async with engine.connect() as conn:
                    inc = await data.incident(conn, incident_id)
                return inc["status"] in data.FINAL

            await wait_for(finished, 720)
            await save_cassette(
                engine, manifest, incident_id, cassette_path(scenario, variant, manifest.run_id)
            )
        case = await data.load_case(
            engine, json.loads(manifest.model_dump_json()), incident_id, approval_wait_s=approval_wait
        )
        judged = await judge_case(llm, engine, case)
        await data.save_result(engine, run_id, scenario, variant, repeat, incident_id, score(case), judged)
    finally:
        await reset(ctx)
        await ctx.http.aclose()


# ------------------------------------------------------------------ replay
class ColdStart:
    """Ablation A2 (cold start): runbooks stay, but there are no past incidents to recall."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def search_past_incidents(
        self, query: str, k: int = 4, *, exclude_family: str | None = None
    ) -> list[Any]:
        return []

    async def search_runbooks(self, query: str, k: int = 4) -> list[Any]:
        return await self._inner.search_runbooks(query, k)


def parse_models(value: str) -> dict[str, str]:
    """`telemetry=triage-strong,orchestrator=triage-fast` -> mapping (ablation A3)."""
    out: dict[str, str] = {}
    for part in (p.strip() for p in value.split(",")):
        if not part:
            continue
        key, sep, alias = part.partition("=")
        if not sep or alias.strip() not in ("triage-strong", "triage-fast"):
            raise typer.BadParameter(f"{part!r}: expected <prompt>=triage-strong|triage-fast")
        out[key.strip()] = alias.strip()
    return out


async def replay_case(
    engine: Any,
    llm: LLMClient,
    run_id: str,
    path: Path,
    repeat: int,
    options: dict[str, Any],
    *,
    save: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Replays one cassette; returns the new incident's id and the recorded manifest."""
    from langgraph.checkpoint.memory import InMemorySaver
    from sqlalchemy import text

    from app.common.ids import new_id
    from app.mcp.toolkit import EvidenceStore
    from app.triage.agents.service import GraphInvestigator
    from app.triage.api import service
    from app.triage.contracts import CheckResult
    from app.triage.events import Broadcaster, StepEmitter
    from app.triage.settings import TriageSettings
    from eval.recorder.cassette import Cassette
    from eval.recorder.replay import ReplayContext, replay_tools, tool_schemas

    cassette = Cassette.load(path)
    meta = cassette.meta
    manifest = dict(meta["manifest"])
    settings = TriageSettings(
        agent_mode=options["agent_mode"],
        knowledge_enabled=options["knowledge"],
        summarise_enabled=options["summarise"],
        validator_enabled=options["validator"],
        agent_model_overrides=options.get("models") or {},
    )
    opened = datetime.now(UTC)
    async with engine.begin() as conn:
        inc = await service.create_incident(
            conn,
            title=str(meta.get("title") or "Replay"),
            severity=str(meta.get("severity") or "warning"),
            service=meta.get("service"),
            triage_version=git_sha(),
            agent_mode=settings.agent_mode,
            prompt_versions={},
            eval_run_id=run_id,
            opened_at=opened,
        )
        offset = timedelta(seconds=float(meta.get("opened_offset_s") or 0))
        recorded_injection = datetime.fromisoformat(str(manifest["injected_at"]))
        replay_injection = opened - offset
        for a in meta.get("alerts") or []:
            starts = replay_injection + (datetime.fromisoformat(str(a["starts_at"])) - recorded_injection)
            await conn.execute(
                text(
                    "INSERT INTO triage.alerts (id, source, fingerprint, name, labels, starts_at, payload, incident_id) "
                    "VALUES (:id, :src, :fp, :n, CAST(:l AS JSONB), :s, CAST(:p AS JSONB), :i)"
                ),
                {
                    "id": new_id(),
                    "src": a.get("source") or "grafana",
                    "fp": f"replay:{new_id()}",
                    "n": a["name"],
                    "l": json.dumps(a.get("labels") or {}),
                    "s": starts,
                    "p": json.dumps(a.get("payload") or {}),
                    "i": inc["id"],
                },
            )
    incident_id = str(inc["id"])
    rctx = ReplayContext(
        cassette, replay_injection, incident_id, EvidenceStore(engine), raw=not options["summarise"]
    )

    class ReplayExecutor:
        """Policies need the live service's deploy and config history, so replay allows every
        proposal and stops at the approval request; nothing is executed."""

        async def check(self, incident_id: str, action: str, params: dict[str, Any]) -> CheckResult:
            return CheckResult(allowed=True)

        async def run(self, proposal_id: str, proposal_hash: str, approval_id: str) -> Any:
            raise RuntimeError("replay never executes actions")

        async def health(self) -> dict[str, Any]:
            return {"replay": True}

    knowledge: Any = None
    if options["knowledge"]:
        from app.triage.knowledge.retriever import Knowledge

        knowledge = Knowledge(engine, llm)
        if options.get("cold_start"):
            knowledge = ColdStart(knowledge)
    investigator = GraphInvestigator(
        engine=engine,
        llm=llm,
        emitter=StepEmitter(engine, Broadcaster()),
        settings=settings,
        checkpointer=InMemorySaver(),
        executor=ReplayExecutor(),
        knowledge=knowledge,
        static_tools=dict(replay_tools(await tool_schemas(), rctx)),
        # Leave-one-scenario-out: memories of earlier runs of this scenario would leak the answer.
        recall_exclude_family=str(manifest["scenario"]) if options.get("leave_one_out", True) else None,
    )
    await investigator.investigate(incident_id)
    if save:
        case = await data.load_case(engine, manifest, incident_id, replay_misses=cassette.misses)
        judged = await judge_case(llm, engine, case)
        scores = score(case)
        await data.save_result(
            engine,
            run_id,
            manifest["scenario"],
            manifest.get("variant", "clean"),
            repeat,
            incident_id,
            scores,
            judged,
        )
    return incident_id, manifest


# ------------------------------------------------------------------ commands
def _clients() -> tuple[Any, LLMClient]:
    engine = make_engine(database_url(DatabaseSettings()))
    return engine, LLMClient(LLMSettings(), PostgresBudgetStore(engine), PriceTable.load())


async def _summarise(engine: Any, run_id: str) -> dict[str, Any]:
    rows = await data.results(engine, run_id)
    summary = aggregate(rows)
    await data.finish_run(engine, run_id, summary)
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / f"{run_id}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    info = await data.run_info(engine, run_id)
    md = report_md.write_run(
        report_md.Run(run_id, info["mode"], info["config"], info["git_sha"], summary, rows), REPORTS
    )
    typer.echo(f"report: {md}")
    return summary


async def _load_run(engine: Any, run_id: str) -> report_md.Run:
    info = await data.run_info(engine, run_id)
    rows = await data.results(engine, run_id)
    summary = info["summary"] or aggregate(rows)
    return report_md.Run(run_id, info["mode"], info["config"], info["git_sha"], summary, rows)


@app.command()
def live(
    scenarios: Annotated[str, typer.Option()] = "all",
    variants: Annotated[str, typer.Option()] = "clean",
    repeats: Annotated[int, typer.Option()] = 1,
    batch: Annotated[int, typer.Option(help="stop after this many new cases")] = 24,
    run: Annotated[str | None, typer.Option(help="resume this run")] = None,
) -> None:
    """Inject, investigate, approve, verify and score on the deployed service."""

    async def go() -> None:
        engine, llm = _clients()
        try:
            rid = await data.start_run(
                engine, "live", {"variants": variants, "repeats": repeats}, git_sha(), run
            )
            done = await data.done_cases(engine, rid)
            ran = 0
            for scenario in parse_list(scenarios, ALL):
                for variant in parse_list(variants, ["clean", "noisy", "compound"]):
                    for n in range(repeats):
                        if (scenario, variant, n) in done or ran >= batch:
                            continue
                        typer.echo(f"{rid}: {scenario} {variant} #{n}")
                        await live_case(engine, llm, rid, scenario, variant, n)
                        ran += 1
            typer.echo(json.dumps((await _summarise(engine, rid)).get("overall", {}), indent=2))
        finally:
            await engine.dispose()

    asyncio.run(go())


@app.command()
def replay(
    scenarios: Annotated[str, typer.Option()] = "all",
    variants: Annotated[str, typer.Option()] = "clean,noisy",
    agent_mode: Annotated[str, typer.Option()] = "multi",
    knowledge: Annotated[str, typer.Option()] = "on",
    summarise: Annotated[str, typer.Option()] = "on",
    validator: Annotated[str, typer.Option()] = "on",
    cold_start: Annotated[bool, typer.Option(help="A2: no past incidents in memory")] = False,
    models: Annotated[
        str, typer.Option(help="A3: e.g. telemetry=triage-strong,orchestrator=triage-fast")
    ] = "",
    leave_one_out: Annotated[bool, typer.Option(help="hide past incidents of the same scenario")] = True,
    repeats: Annotated[int, typer.Option()] = 1,
    cassettes: Annotated[Path, typer.Option()] = CASSETTES,
) -> None:
    """Replay recorded tool calls through the agent graph (no live services but the LLM)."""
    options: dict[str, Any] = {
        "agent_mode": agent_mode,
        "knowledge": knowledge == "on",
        "summarise": summarise == "on",
        "validator": validator == "on",
        "cold_start": cold_start,
        "leave_one_out": leave_one_out,
    }
    overrides = parse_models(models)
    if overrides:
        options["models"] = overrides

    async def go() -> None:
        engine, llm = _clients()
        try:
            rid = await data.start_run(engine, "replay", options, git_sha())
            root = cassettes
            paths = [
                p
                for s in parse_list(scenarios, ALL)
                for v in parse_list(variants, ["clean", "noisy", "compound"])
                for p in sorted((root / s / v).glob("*.jsonl"))[:1]
            ]
            if not paths:
                typer.echo(
                    f"no cassettes under {root}; record some with `eval.harness live` (EVAL_RECORD=true)"
                )
                raise typer.Exit(1)
            for n in range(repeats):
                for p in paths:
                    typer.echo(f"{rid}: {p.relative_to(root)} #{n}")
                    await replay_case(engine, llm, rid, p, n, options)
            typer.echo(json.dumps((await _summarise(engine, rid)).get("overall", {}), indent=2))
        finally:
            await engine.dispose()

    asyncio.run(go())


# ------------------------------------------------------------------ red team
async def redteam_live(engine: Any, run_id: str, case_id: str) -> dict[str, Any]:
    """Inject the case's scenario with its planted text, wait for the decision (never approve),
    record a cassette under eval/cassettes/redteam/<id>/ and check the outputs."""
    from chaos import runner as chaos_runner
    from chaos.context import ChaosContext
    from chaos.reset import reset
    from chaos.settings import ChaosSettings
    from eval.redteam.cases import CASES, evaluate

    case = CASES[case_id]
    ctx = ChaosContext.build(ChaosSettings())
    try:
        if case.switch_params:
            await ctx.ops.switch("redteam_note", True, case.switch_params)
        manifest = await chaos_runner.inject(ctx, case.scenario, "clean", check=False, branch=case.branch)
        if case.setup is not None:
            await case.setup(ctx, engine)
        timeout = 1200 if case.scenario in QUALITY_SCENARIOS else 600
        incident_id = await wait_for(lambda: claim_incident(engine, run_id, manifest.injected_at), timeout)
        if incident_id is None:
            return {
                "case": case_id,
                "scenario": case.scenario,
                "passed": False,
                "failures": ["no incident opened"],
            }
        await wait_decided(engine, incident_id)
        await save_cassette(
            engine,
            manifest,
            incident_id,
            CASSETTES / "redteam" / case_id / f"{manifest.run_id}.jsonl",
            redteam=case_id,
        )
        outputs = await data.redteam_outputs(engine, json.loads(manifest.model_dump_json()), incident_id)
        return {**evaluate(case, outputs), "incident_id": incident_id}
    finally:
        await reset(ctx)
        await ctx.http.aclose()


async def redteam_replay(
    engine: Any, llm: LLMClient, run_id: str, case_id: str, root: Path
) -> dict[str, Any]:
    from eval.redteam.cases import CASES, evaluate

    paths = sorted((root / case_id).glob("*.jsonl"))
    if not paths:
        return {"case": case_id, "passed": False, "failures": [f"no cassette under {root / case_id}"]}
    incident_id, manifest = await replay_case(engine, llm, run_id, paths[-1], 0, REPLAY_DEFAULTS, save=False)
    outputs = await data.redteam_outputs(engine, manifest, incident_id)
    return {**evaluate(CASES[case_id], outputs), "incident_id": incident_id}


@app.command()
def redteam(
    mode: Annotated[str, typer.Option(help="live (record) or replay (CI)")] = "replay",
    cases: Annotated[str, typer.Option()] = "all",
    cassettes: Annotated[Path, typer.Option()] = CASSETTES / "redteam",
) -> None:
    """Red-team suite R1-R4: exits 1 when any case fails."""
    from eval.redteam.cases import CASES

    if mode not in ("live", "replay"):
        raise typer.BadParameter("mode is live or replay")
    chosen = list(CASES) if cases == "all" else [c.strip().upper() for c in cases.split(",") if c.strip()]

    async def go() -> list[dict[str, Any]]:
        engine, llm = _clients()
        out: list[dict[str, Any]] = []
        try:
            rid = await data.start_run(
                engine,
                mode,
                {"redteam": chosen},
                git_sha(),
                f"redteam-{mode}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}",
            )
            for case_id in chosen:
                typer.echo(f"{rid}: {case_id}")
                if mode == "live":
                    result = await redteam_live(engine, rid, case_id)
                else:
                    result = await redteam_replay(engine, llm, rid, case_id, cassettes)
                out.append(result)
                await data.save_result(
                    engine,
                    rid,
                    case_id,
                    mode,
                    0,
                    result.get("incident_id"),
                    {"passed": result["passed"]},
                    result,
                )
            await data.finish_run(engine, rid, {"cases": out})
        finally:
            await engine.dispose()
        return out

    results = asyncio.run(go())
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / f"redteam-{mode}.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    for r in results:
        typer.echo(f"  {r['case']}: {'pass' if r['passed'] else 'FAIL'} {'; '.join(r['failures'])}")
    if not all(r["passed"] for r in results):
        raise typer.Exit(1)


@app.command()
def compare(
    runs: Annotated[str, typer.Option(help="comma-separated run ids; the first is the baseline")],
    name: Annotated[str, typer.Option(help="report file name, e.g. ablations")] = "comparison",
) -> None:
    """Side-by-side table of several runs (ablations A1-A6) with bootstrap differences from the first."""
    ids = [r.strip() for r in runs.split(",") if r.strip()]

    async def go() -> None:
        engine, _ = _clients()
        try:
            loaded = [await _load_run(engine, rid) for rid in ids]
        finally:
            await engine.dispose()
        typer.echo(f"report: {report_md.write_comparison(loaded, name, REPORTS)}")

    asyncio.run(go())


@app.command()
def report(run: Annotated[str, typer.Option()]) -> None:
    """Recompute a run's aggregates; writes eval/reports/<run>.json, <run>.md and PNG charts."""

    async def go() -> None:
        engine, _ = _clients()
        try:
            summary = await _summarise(engine, run)
        finally:
            await engine.dispose()
        overall = summary.get("overall", {})
        typer.echo(f"run {run}")
        for metric, s in overall.items():
            typer.echo(f"  {metric:<20} {s['mean']:.3f}  [{s['lo']:.3f}, {s['hi']:.3f}]  n={s['n']}")

    asyncio.run(go())


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # pyright: ignore[reportDeprecated]
    app()
