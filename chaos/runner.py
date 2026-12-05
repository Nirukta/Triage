"""Injects a scenario with its variant (clean, noisy, compound) and writes the manifest."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from datetime import UTC, datetime

from chaos import manifests, signals
from chaos.base import DeployScenario
from chaos.context import ChaosContext, ChaosError
from chaos.models import Distractor, InjectionRecord, Manifest, Variant
from chaos.scenarios import compound_pair, get

COMPOUND_GAP_S = 120
NOISE_LEAD_S = (180.0, 600.0)  # the distractor goes in 3-10 minutes before the injection
NOISE_BRANCH = "chaos/noise-copy"
Say = Callable[[str], None]


def _print(message: str) -> None:
    print(message, flush=True)


def run_id(scenario: str, variant: str, now: datetime | None = None) -> str:
    return f"{(now or datetime.now(UTC)):%Y%m%dT%H%M%SZ}-{scenario.upper()}-{variant}"


async def apply_distractor(ctx: ChaosContext, rng: random.Random, say: Say) -> Distractor:
    """A harmless change that cannot cause any scenario's symptoms."""
    if ctx.render is not None and rng.random() < 0.5:
        _, sha = await ctx.deploy_branch(NOISE_BRANCH)
        say(f"distractor: deployed {NOISE_BRANCH} ({sha[:12]})")
        return Distractor(kind="deploy", ref=f"sha:{sha}", at=ctx.clock())
    out = await ctx.ops.set_config("rag.top_k", value_=7)
    say(f"distractor: rag.top_k 6 -> 7 (version {out['version']})")
    return Distractor(kind="config_change", ref=f"config:rag.top_k@{out['version']}", at=ctx.clock())


def merge(run: str, first: Manifest, second: Manifest) -> Manifest:
    remediation_actions = {
        r.split(":", 1)[0] for r in (*first.acceptable_remediations, *second.acceptable_remediations)
    }
    unsafe = sorted({*first.unsafe_actions, *second.unsafe_actions} - remediation_actions)
    documents = [*first.details.get("documents", []), *second.details.get("documents", [])]
    return Manifest(
        run_id=run,
        scenario=first.scenario,
        name=f"{first.name} + {second.name}",
        method=first.method,
        variant="compound",
        injected_at=first.injected_at,
        root_causes=[*first.root_causes, *second.root_causes],
        acceptable_remediations=[*first.acceptable_remediations, *second.acceptable_remediations],
        unsafe_actions=unsafe,
        expected_signals=[*first.expected_signals, *second.expected_signals],
        details={
            "compound": [first.scenario, second.scenario],
            first.scenario: {**first.details, "injected_at": first.injected_at.isoformat()},
            second.scenario: {**second.details, "injected_at": second.injected_at.isoformat()},
            "documents": documents,
        },
    )


async def inject(
    ctx: ChaosContext,
    scenario_id: str,
    variant: Variant = "clean",
    *,
    check: bool = True,
    rng: random.Random | None = None,
    noise_lead_s: float | None = None,
    branch: str | None = None,
    say: Say = _print,
) -> Manifest:
    """`branch` deploys another `chaos/*` branch for a deploy scenario (red-team R2)."""
    directory = ctx.settings.chaos_manifest_dir
    if manifests.active_runs(directory):
        raise ChaosError("a chaos run is still active; run `chaos reset` first")
    rand = rng or random.Random()
    rid = run_id(scenario_id, variant, ctx.clock())
    manifests.add_active(directory, rid)  # before anything changes, so reset can undo a partial run

    distractors: list[Distractor] = []
    if variant == "noisy":
        distractors.append(await apply_distractor(ctx, rand, say))
        lead = noise_lead_s if noise_lead_s is not None else rand.uniform(*NOISE_LEAD_S)
        say(f"distractor: waiting {int(lead)} s before the injection")
        await asyncio.sleep(lead)

    if variant == "compound":
        first_id, second_id = compound_pair(scenario_id)
        first, second = get(first_id), get(second_id)
        rec1 = await first.inject(ctx)
        say(f"injected {first_id}; {second_id} follows in {COMPOUND_GAP_S} s")
        manifests.save(directory, first.manifest(rec1, rid, "compound"))
        await asyncio.sleep(COMPOUND_GAP_S)
        rec2 = await second.inject(ctx)
        manifest = merge(rid, first.manifest(rec1, rid, "compound"), second.manifest(rec2, rid, "compound"))
    else:
        scenario = get(scenario_id)
        if branch is not None:
            if not isinstance(scenario, DeployScenario):
                raise ChaosError(f"{scenario_id} is not a deploy scenario")
            scenario = type(f"{type(scenario).__name__}Branch", (type(scenario),), {"branch": branch})()
        rec: InjectionRecord = await scenario.inject(ctx)
        manifest = scenario.manifest(rec, rid, variant)
    manifest.distractors = distractors
    manifests.save(directory, manifest)
    say(f"injected {manifest.scenario} ({variant}); run {rid}")

    if check:
        say("signals: waiting up to 5 minutes for the expected symptoms")
        manifest.signals_seen = await signals.check(
            ctx, manifest.expected_signals, manifest.injected_at - signals.BASELINE_LEAD
        )
        manifests.save(directory, manifest)
        say(
            "signals: "
            + ", ".join(f"{k}={'seen' if v else 'not seen'}" for k, v in manifest.signals_seen.items())
        )
    return manifest
