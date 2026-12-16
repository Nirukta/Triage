"""The dashboards and alert rules in infra/grafana match the spec and the metric catalogue."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.common.metrics import APP_STARTS_15M, CATALOGUE, prometheus_name

PUSH = Path(__file__).resolve().parents[2] / "infra" / "grafana" / "push.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("grafana_push", PUSH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["grafana_push"] = module  # dataclasses look the module up while building
    spec.loader.exec_module(module)
    return module


push = _load()

FUNCTIONS = {
    "histogram_quantile",
    "max_over_time",
    "count_over_time",
    "quantile_over_time",
    "label_replace",
}


def allowed_metrics() -> set[str]:
    names: set[str] = set()
    for d in CATALOGUE:
        base = prometheus_name(d)
        names.add(base)
        if d.kind == "histogram":
            names |= {f"{base}_bucket", f"{base}_count", f"{base}_sum"}
    return names


def metric_names(expr: str) -> set[str]:
    stripped = re.sub(r"\{[^}]*\}", "", expr)
    stripped = re.sub(r"\b(by|without)\s*\([^)]*\)", "", stripped)
    stripped = re.sub(r'"[^"]*"', "", stripped)
    found = set(re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", stripped))
    return found - FUNCTIONS


def test_alert_rule_names() -> None:
    rules = [r for g in push.load_groups() for r in g.rules]
    assert {r.title for r in rules} == {
        "QuillHighErrorRate",
        "QuillLatencySLO",
        "QuillLLMThrottling",
        "QuillLLMErrors",
        "QuillLLMCostSpike",
        "QuillIngestionStalled",
        "ServiceRestarts",
        "MemoryHigh",
    }
    by_title = {r.title: r for r in rules}
    assert by_title["QuillHighErrorRate"].severity == "critical"
    assert by_title["QuillHighErrorRate"].for_ == "2m"
    assert by_title["ServiceRestarts"].for_ == "0m"


def test_rule_payload_shape_and_own_label() -> None:
    rule = next(r for g in push.load_groups() for r in g.rules if r.title == "QuillLatencySLO")
    payload: dict[str, Any] = push.rule_payload(rule, "prom-uid")
    assert payload["labels"]["triage"] == "true"
    assert payload["condition"] == "COND"
    refs = [d["refId"] for d in payload["data"]]
    assert refs == ["A", "B", "COND"]
    assert payload["data"][0]["datasourceUid"] == "prom-uid"
    assert payload["data"][-1]["model"]["expression"] == "$A > 3 || $B > 2.5"


def test_ratios_and_quantiles_drop_nan_so_quiet_periods_do_not_fire() -> None:
    for group in push.load_groups():
        for rule in group.rules:
            for expr in rule.queries.values():
                if "histogram_quantile(" in expr or "/ sum" in expr:
                    assert ">= 0" in expr, rule.title


def test_restart_rule_uses_shared_query() -> None:
    rule = next(r for g in push.load_groups() for r in g.rules if r.title == "ServiceRestarts")
    assert rule.queries["A"] == APP_STARTS_15M


def test_five_dashboards_with_spec_uids() -> None:
    assert {b["uid"] for b in push.load_dashboards()} == {
        "quill-overview",
        "quill-datastores",
        "quill-llm",
        "quill-rag-quality",
        "triage-self",
    }


def test_every_promql_metric_is_in_the_catalogue() -> None:
    allowed = allowed_metrics()
    exprs = [q for g in push.load_groups() for r in g.rules for q in r.queries.values()]
    for board in push.load_dashboards():
        for panel in board["panels"]:
            for t in panel.get("targets", []):
                if t.get("datasource", {}).get("type") == "prometheus":
                    exprs.append(t["expr"])
    unknown = {m for e in exprs for m in metric_names(e)} - allowed
    assert not unknown, f"metrics not in the catalogue: {sorted(unknown)}"


def test_check_rule_rejects_condition_on_unknown_query() -> None:
    bad = push.Rule("u", "T", "g", "f", "1m", "warning", "quill-api", "s", {"A": "up"}, "$B > 1")
    with pytest.raises(ValueError, match="condition"):
        push.check_rule(bad, "x.yaml")
