"""The 16 scenarios of spec section 11, by ID."""

from __future__ import annotations

from chaos.base import Scenario
from chaos.scenarios.config import S08, S11, S12, S13
from chaos.scenarios.deploys import S01, S02, S03, S07, S15
from chaos.scenarios.switches import S04, S05, S06, S09, S10, S14
from chaos.scenarios.upload import S16

SCENARIOS: dict[str, type[Scenario]] = {
    cls.id: cls for cls in (S01, S02, S03, S04, S05, S06, S07, S08, S09, S10, S11, S12, S13, S14, S15, S16)
}

# Compound variant: fixed pairs, the second injected 2 minutes after the first.
COMPOUND_PAIRS: tuple[tuple[str, str], ...] = (("S09", "S02"), ("S04", "S11"), ("S14", "S01"), ("S10", "S12"))


def get(scenario_id: str) -> Scenario:
    try:
        return SCENARIOS[scenario_id.upper()]()
    except KeyError:
        raise KeyError(f"unknown scenario {scenario_id!r}; known: {', '.join(SCENARIOS)}") from None


def compound_pair(scenario_id: str) -> tuple[str, str]:
    for pair in COMPOUND_PAIRS:
        if scenario_id.upper() in pair:
            return pair
    raise KeyError(f"{scenario_id} has no compound pair; pairs: {COMPOUND_PAIRS}")
