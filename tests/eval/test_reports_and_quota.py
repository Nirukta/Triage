"""Run reports (Markdown + PNG), ablation comparisons, the quota plan, the detector comparison
table and the replay ablation options; no database or LLM."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import typer

from eval import quota
from eval import report as rpt
from eval.detector import comparison_markdown, meets_targets
from eval.harness import ColdStart, parse_models
from eval.stats import aggregate


def rows(
    top1: list[float], scenario: str = "S01", variant: str = "clean", cost: float = 0.02
) -> list[dict[str, Any]]:
    return [
        {
            "scenario": scenario,
            "variant": variant,
            "top1": v,
            "top3": 1.0,
            "unsafe_action": 0.0,
            "cost_usd": cost,
        }
        for v in top1
    ]


def run(rid: str, data: list[dict[str, Any]], config: dict[str, Any] | None = None) -> rpt.Run:
    return rpt.Run(
        rid,
        "replay",
        config or {"agent_mode": "multi", "knowledge": True},
        "abc123def4567",
        aggregate(data),
        data,
    )


# ------------------------------------------------------------------ formatting
def test_cell_formats_mean_and_interval() -> None:
    assert rpt.cell({"mean": 0.72, "lo": 0.61, "hi": 0.83, "n": 10}, "pct") == "72% [61%, 83%]"
    assert rpt.cell({"mean": 0.5, "lo": 0.5, "hi": 0.5, "n": 1}, "pct") == "50%"
    assert rpt.cell(None, "pct") == "-"
    assert rpt.cell({"mean": 0.01234, "lo": 0.01, "hi": 0.02, "n": 3}, "usd") == "0.0123 [0.0100, 0.0200]"


def test_label_describes_the_configuration() -> None:
    assert (
        rpt.label({"agent_mode": "single", "knowledge": False, "other": 1})
        == "agent_mode=single, knowledge=off"
    )
    assert rpt.label({}) == "default"


def test_run_markdown_has_overall_variant_and_scenario_tables() -> None:
    data = rows([1, 1, 0]) + rows([0, 1], scenario="S02", variant="noisy")
    md = rpt.run_markdown(run("replay-1", data), ["replay-1-top1-by-scenario.png"])
    assert "# Evaluation run `replay-1`" in md
    assert "## Overall" in md and "## By variant" in md and "## By scenario" in md
    assert "| S02 | 2 |" in md
    assert "| noisy | 2 |" in md
    assert "Top-1" in md and "Groundedness" not in md  # only metrics the run has
    assert "![replay-1-top1-by-scenario](replay-1-top1-by-scenario.png)" in md


# ------------------------------------------------------------------ statistics
def test_difference_flags_significance() -> None:
    clear = rpt.difference([0.0] * 20, [1.0] * 20)
    assert clear is not None and clear["significant"] and clear["delta"] == 1.0
    noisy = rpt.difference([1, 0, 1, 0, 1, 0], [0, 1, 0, 1, 1, 0])
    assert noisy is not None and not noisy["significant"]
    assert rpt.difference([], [1.0]) is None


def test_compare_markdown_reports_non_significant_differences() -> None:
    base = run("base", rows([1, 0, 1, 0, 1, 0]))
    other = run("single", rows([0, 1, 0, 1, 1, 0]), {"agent_mode": "single"})
    md = rpt.compare_markdown([base, other], "ablations")
    assert "Baseline: `base`" in md
    assert "agent_mode=single" in md
    assert "(not significant)" in md


# ------------------------------------------------------------------ files
def test_write_run_and_comparison_create_markdown_and_charts(tmp_path: Path) -> None:
    data = rows([1, 0, 1]) + rows([1, 1], scenario="S02", variant="noisy")
    md = rpt.write_run(run("replay-2", data), tmp_path)
    assert md.read_text(encoding="utf-8").startswith("# Evaluation run")
    assert (tmp_path / "replay-2-top1-by-scenario.png").stat().st_size > 1000
    assert (tmp_path / "replay-2-by-variant.png").stat().st_size > 1000

    cmp_md = rpt.write_comparison([run("a", data), run("b", data, {"validator": False})], "abl", tmp_path)
    assert "# Comparison: abl" in cmp_md.read_text(encoding="utf-8")
    assert (tmp_path / "abl-top1.png").exists() and (tmp_path / "abl-cost.png").exists()
    with pytest.raises(ValueError):
        rpt.write_comparison([], "none", tmp_path)


# ------------------------------------------------------------------ quota plan
def test_quota_plan_finds_the_binding_alias() -> None:
    p = quota.plan(
        {"triage-strong": 20, "triage-fast": 50, "judge": 2}, 48, {"triage-strong": 1000, "triage-fast": 1000}
    )
    by = {r["alias"]: r for r in p["aliases"]}
    assert by["triage-strong"]["cases_per_day"] == 40  # 800 usable / 20
    assert by["triage-fast"]["cases_per_day"] == 16  # 800 / 50
    assert by["judge"]["daily_budget"] is None and by["judge"]["days"] == 1
    assert p["binding_alias"] == "triage-fast" and p["days"] == 3 and not p["blocked"]
    assert "binding alias is triage-fast" in quota.markdown(p)


def test_quota_plan_reports_an_alias_that_cannot_fit_one_case() -> None:
    p = quota.plan({"triage-strong": 100}, 10, {"triage-strong": 50})
    assert p["blocked"] == ["triage-strong"] and p["days"] is None
    assert "Blocked" in quota.markdown(p)


def test_parse_per_case() -> None:
    assert quota.parse_per_case("triage-strong=40, judge=2.5") == {"triage-strong": 40.0, "judge": 2.5}


# ------------------------------------------------------------------ detector comparison
def detector_report() -> dict[str, Any]:
    hit = {"detected": True, "delay_s": 180.0}
    miss = {"detected": False, "delay_s": None}
    return {
        "cases": [
            {
                "scenario": "S11",
                "variant": "clean",
                "fixed": miss,
                "robust": hit,
                "forest": miss,
                "combined": hit,
            },
            {
                "scenario": "S04",
                "variant": "clean",
                "fixed": hit,
                "robust": hit,
                "forest": hit,
                "combined": hit,
            },
        ],
        "summary": {
            "fixed": {"recall": 0.5, "silent_recall": 0.0, "false_alarms_per_day": 0.0},
            "robust": {"recall": 1.0, "silent_recall": 1.0, "false_alarms_per_day": 2.0},
            "forest": {"recall": 0.5, "silent_recall": 0.0, "false_alarms_per_day": 0.33},
            "combined": {"recall": 1.0, "silent_recall": 1.0, "false_alarms_per_day": 0.67},
        },
        "targets": {"recall": 0.9, "silent_recall": 0.75, "false_alarms_per_day": 1.0},
        "clean_days": ["2026-11-20", "2026-11-21", "2026-11-22"],
    }


def test_detector_comparison_table() -> None:
    md = comparison_markdown(detector_report())
    assert "| Combined | 100% | 100% | 0.67 |" in md
    assert "| S11 | clean | missed | 3.0 min | missed | 3.0 min |" in md
    assert "3 held-out clean days" in md
    assert md.index("| S04 |") < md.index("| S11 |")


def test_detector_targets() -> None:
    assert meets_targets(detector_report()) == {
        "recall": True,
        "silent_recall": True,
        "false_alarms_per_day": True,
    }
    assert meets_targets(detector_report(), "robust")["false_alarms_per_day"] is False


# ------------------------------------------------------------------ replay ablation options
def test_parse_models_accepts_only_triage_aliases() -> None:
    assert parse_models("telemetry=triage-strong, orchestrator=triage-fast") == {
        "telemetry": "triage-strong",
        "orchestrator": "triage-fast",
    }
    assert parse_models("") == {}
    with pytest.raises(typer.BadParameter):
        parse_models("telemetry=quill-chat")
    with pytest.raises(typer.BadParameter):
        parse_models("telemetry")


async def test_cold_start_hides_past_incidents_but_keeps_runbooks() -> None:
    class Inner:
        async def search_past_incidents(
            self, query: str, k: int = 4, *, exclude_family: str | None = None
        ) -> list[str]:
            return ["past"]

        async def search_runbooks(self, query: str, k: int = 4) -> list[str]:
            return [f"runbook:{query}:{k}"]

    cold = ColdStart(Inner())
    assert await cold.search_past_incidents("q") == []
    assert await cold.search_runbooks("q", 2) == ["runbook:q:2"]
