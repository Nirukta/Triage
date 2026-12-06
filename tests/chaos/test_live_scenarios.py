"""Live chaos tests (spec, chaos framework milestone): each scenario injects, shows every expected
signal within 5 minutes, and resets to baseline within 15 minutes; one noisy and one compound run
succeed too.

They break the target service on purpose, so they never run in CI's default selection
(`-m 'not integration and not chaos'`). Run them against a stack meant for it:

    CHAOS_ALLOWED=true uv run pytest -m chaos tests/chaos/test_live_scenarios.py -k S04
    # or the eval-live workflow with suite=chaos

They need the chaos CLI's settings (CHAOS_TARGET_URL, the ops and admin tokens, Grafana read
access for the signals, and the Render and GitHub tokens for deploy scenarios).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

import pytest

from chaos import manifests, runner
from chaos.context import ChaosContext
from chaos.models import Manifest, Variant
from chaos.reset import SETTLE_S, reset
from chaos.scenarios import SCENARIOS
from chaos.settings import ChaosSettings
from chaos.signals import BASELINE_LEAD, back_to_baseline

pytestmark = pytest.mark.chaos

SIGNALS_WITHIN_S = 5 * 60
RESET_WITHIN_S = 15 * 60


@pytest.fixture
async def ctx() -> AsyncIterator[ChaosContext]:
    settings = ChaosSettings()
    if not settings.chaos_allowed:
        pytest.skip("CHAOS_ALLOWED is not true")
    context = ChaosContext.build(settings)
    if context.prometheus is None:
        await context.http.aclose()
        pytest.skip("GRAFANA_PROM_URL and GRAFANA_READ_TOKEN are needed to check signals")
    if manifests.active_runs(settings.chaos_manifest_dir):
        await reset(context)  # a previous run was interrupted
    try:
        yield context
    finally:
        await context.http.aclose()


async def inject_check_reset(ctx: ChaosContext, scenario: str, variant: Variant) -> Manifest:
    try:
        manifest = await runner.inject(ctx, scenario, variant, check=True)
    except BaseException:
        await reset(ctx)
        raise
    missing = [name for name, seen in manifest.signals_seen.items() if not seen]

    started = time.monotonic()
    await reset(ctx, wait=False)
    recovered = await back_to_baseline(
        ctx,
        manifest.expected_signals,
        manifest.injected_at - BASELINE_LEAD,
        timeout_s=max(0.0, RESET_WITHIN_S - (time.monotonic() - started)),
    )
    elapsed = time.monotonic() - started
    await asyncio.sleep(SETTLE_S)  # the next test starts from a quiet service

    assert not missing, f"{scenario} {variant}: signals not seen within {SIGNALS_WITHIN_S} s: {missing}"
    assert recovered, f"{scenario} {variant}: not back to baseline within {RESET_WITHIN_S} s"
    assert elapsed <= RESET_WITHIN_S
    return manifest


@pytest.mark.parametrize("scenario", list(SCENARIOS))
async def test_clean_scenario_injects_and_resets(ctx: ChaosContext, scenario: str) -> None:
    manifest = await inject_check_reset(ctx, scenario, "clean")
    assert manifest.scenario == scenario
    assert manifest.root_causes


async def test_noisy_variant(ctx: ChaosContext) -> None:
    manifest = await inject_check_reset(ctx, "S04", "noisy")
    assert manifest.distractors, "the noisy variant records its distractor"


async def test_compound_variant(ctx: ChaosContext) -> None:
    manifest = await inject_check_reset(ctx, "S04", "compound")
    assert len(manifest.root_causes) == 2
