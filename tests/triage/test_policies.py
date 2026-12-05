"""Every executor policy and its reason code (SEC-05), plus the parameter validators."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.triage.executor.actions import params as P
from app.triage.executor.policies import (
    allowlist,
    cooldown,
    daily_limit,
    evaluate,
    grounding,
    kill_switch,
    relevance,
    single_flight,
)
from app.triage.executor.policies.context import DeployView, HypothesisView, PolicyContext, sha_matches

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
SHAS = ["aaaaaaa1111", "bbbbbbb2222", "ccccccc3333", "ddddddd4444"]  # oldest → current


def hyp(
    status: str = "supported",
    conf: float = 0.9,
    ev: tuple[str, ...] = ("e1", "e2"),
    cat: str = "deploy",
    ref: str | None = "ddddddd4444",
    statement: str = "the latest deploy broke chat",
) -> HypothesisView:
    return HypothesisView("h1", statement, cat, status, conf, ev, ref)


def ctx(action: str = "rollback_deploy", params: dict[str, Any] | None = None, **kw: Any) -> PolicyContext:
    base = PolicyContext(
        incident_id="i1",
        action=action,
        params={"sha": "ccccccc3333"} if params is None else params,
        now=NOW,
        env_actions_enabled=True,
        settings_kill_switch=False,
        hypotheses=(hyp(),),
        evidence_sources={"e1": "metrics", "e2": "git", "e3": "metrics"},
        deploys=tuple(DeployView(s, NOW - timedelta(hours=4 - i)) for i, s in enumerate(SHAS)),
        config_versions={"rag.top_k": (1, 2, 3)},
        config_active={"rag.top_k": 3},
        config_keys=frozenset({"rag.top_k", "prompt.chat"}),
    )
    return replace(base, **kw)


def code(policy: Any, c: PolicyContext) -> str | None:
    f = policy(c)
    return None if f is None else f.code


# ---------------------------------------------------------------- allowlist
def test_allowlist_accepts_valid_rollback() -> None:
    assert code(allowlist.check, ctx()) is None


def test_allowlist_unknown_action() -> None:
    assert code(allowlist.check, ctx("drop_database", {})) == "not_allowlisted"


@pytest.mark.parametrize(
    ("action", "params"),
    [
        ("rollback_deploy", {"sha": "xyz"}),
        ("rollback_deploy", {"sha": "ccccccc3333", "extra": 1}),
        ("toggle_flag", {"name": "fault_api_latency", "enabled": False}),
        ("flush_cache", {"namespace": "everything"}),
        ("reindex_documents", {}),
        ("reindex_documents", {"changed_since": (datetime.now(UTC) - timedelta(days=3)).isoformat()}),
        ("reindex_documents", {"document_ids": [f"d{i}" for i in range(201)]}),
        ("revert_config", {"key": "rag.top_k", "version": 0}),
    ],
)
def test_allowlist_bad_shapes(action: str, params: dict[str, Any]) -> None:
    assert code(allowlist.check, ctx(action, params)) == "bad_params"


@pytest.mark.parametrize(
    ("sha", "deploys", "ok", "expected"),
    [
        ("ddddddd4444", None, {}, "bad_params"),  # current deploy
        ("eeeeeee5555", None, {}, "bad_params"),  # not in history
        ("aaaaaaa1111", None, {}, "bad_params"),  # beyond the two most recent previous deploys
        ("bbbbbbb2222", None, {}, None),  # second most recent previous
        ("ccccccc3333", None, {"ccccccc3333": False}, "bad_params"),  # deploy failed
        ("ccccccc3333", (), {}, "bad_params"),  # no history
    ],
)
def test_allowlist_rollback_targets(
    sha: str, deploys: tuple[DeployView, ...] | None, ok: dict[str, bool], expected: str | None
) -> None:
    c = ctx(params={"sha": sha}, deploy_ok=ok)
    if deploys is not None:
        c = replace(c, deploys=deploys)
    assert code(allowlist.check, c) == expected


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"key": "rag.top_k", "version": 2}, None),
        ({"key": "rag.top_k", "version": 3}, "bad_params"),  # already active
        ({"key": "rag.top_k", "version": 9}, "bad_params"),  # no such version
        ({"key": "nope", "version": 1}, "bad_params"),  # unknown key
    ],
)
def test_allowlist_revert_config(params: dict[str, Any], expected: str | None) -> None:
    assert code(allowlist.check, ctx("revert_config", params)) == expected


def test_allowlist_quarantine_requires_existing_document() -> None:
    p = {"document_id": "doc1"}
    assert code(allowlist.check, ctx("quarantine_document", p, document_exists=False)) == "bad_params"
    assert code(allowlist.check, ctx("quarantine_document", p, document_exists=True)) is None


@pytest.mark.parametrize(
    ("action", "params"),
    [
        ("restart_service", {}),
        ("toggle_flag", {"name": "debug_logging", "enabled": False}),
        ("switch_llm_fallback", {"enabled": True}),
        ("flush_cache", {"namespace": "answers"}),
        ("pause_ingestion", {"paused": True}),
        ("reindex_documents", {"document_ids": ["d1"]}),
        ("reindex_documents", {"changed_since": (datetime.now(UTC) - timedelta(hours=1)).isoformat()}),
        ("reindex_documents", {"changed_since": datetime.now().replace(tzinfo=None).isoformat()}),
    ],
)
def test_allowlist_valid_other_actions(action: str, params: dict[str, Any]) -> None:
    assert code(allowlist.check, ctx(action, params)) is None


# ---------------------------------------------------------------- kill switch
def test_kill_switch() -> None:
    assert code(kill_switch.check, ctx()) is None
    assert code(kill_switch.check, ctx(env_actions_enabled=False)) == "actions_disabled"
    assert code(kill_switch.check, ctx(settings_kill_switch=True)) == "actions_disabled"


# ---------------------------------------------------------------- grounding
@pytest.mark.parametrize(
    ("h", "expected"),
    [
        (hyp(), None),
        (hyp(status="open"), "insufficient_evidence"),
        (hyp(conf=0.74), "insufficient_evidence"),
        (hyp(ev=("e1", "e3")), "insufficient_evidence"),  # one source (metrics twice)
        (hyp(ev=("e1", "missing")), "insufficient_evidence"),
    ],
)
def test_grounding(h: HypothesisView, expected: str | None) -> None:
    assert code(grounding.check, ctx(hypotheses=(h,))) == expected


def test_grounding_without_hypotheses() -> None:
    assert code(grounding.check, ctx(hypotheses=())) == "insufficient_evidence"


# ---------------------------------------------------------------- cooldown and daily limit
def test_cooldown() -> None:
    assert code(cooldown.check, ctx()) is None
    assert code(cooldown.check, ctx(executed_at=(NOW - timedelta(minutes=11),))) is None
    f = cooldown.check(ctx(executed_at=(NOW - timedelta(minutes=3),)))
    assert f is not None and f.code == "cooldown" and "8 min" in f.detail


def test_daily_limit() -> None:
    nine = tuple(NOW - timedelta(hours=i + 1) for i in range(9))
    assert code(daily_limit.check, ctx(executed_at=nine)) is None
    ten = (*nine, NOW - timedelta(minutes=30))
    assert code(daily_limit.check, ctx(executed_at=ten)) == "daily_limit"
    old = tuple(NOW - timedelta(hours=25 + i) for i in range(20))
    assert code(daily_limit.check, ctx(executed_at=old)) is None


# ---------------------------------------------------------------- relevance
@pytest.mark.parametrize(
    ("params", "h", "expected"),
    [
        ({"sha": "ccccccc3333"}, hyp(), None),  # the suspect deploy came after the target
        ({"sha": "ccccccc3333"}, hyp(cat="code_bug", ref="see ddddddd for the change"), None),
        ({"sha": "ccccccc3333"}, hyp(ref="ccccccc3333"), "irrelevant_action"),  # target is the suspect
        ({"sha": "ccccccc3333"}, hyp(cat="config"), "irrelevant_action"),
        ({"sha": "ccccccc3333"}, hyp(status="open"), "irrelevant_action"),
        ({"sha": "ccccccc3333"}, hyp(ref=None), "irrelevant_action"),
        ({"sha": "eeeeeee5555"}, hyp(), "irrelevant_action"),  # not a known deploy
    ],
)
def test_relevance_rollback(params: dict[str, Any], h: HypothesisView, expected: str | None) -> None:
    assert code(relevance.check, ctx("rollback_deploy", params, hypotheses=(h,))) == expected


@pytest.mark.parametrize(
    ("h", "expected"),
    [
        (hyp(cat="config", ref="config rag.top_k v2→v3"), None),
        (hyp(cat="prompt", ref="rag.top_k"), None),
        (hyp(cat="config", ref="prompt.chat"), "irrelevant_action"),
        (hyp(cat="config", ref=None), "irrelevant_action"),
        (hyp(cat="deploy", ref="rag.top_k"), "irrelevant_action"),
    ],
)
def test_relevance_revert_config(h: HypothesisView, expected: str | None) -> None:
    c = ctx("revert_config", {"key": "rag.top_k", "version": 2}, hypotheses=(h,))
    assert code(relevance.check, c) == expected


def test_relevance_revert_config_without_key() -> None:
    c = ctx("revert_config", {}, hypotheses=(hyp(cat="config", ref="rag.top_k"),))
    assert code(relevance.check, c) == "irrelevant_action"


@pytest.mark.parametrize(
    ("h", "expected"),
    [
        (hyp(cat="infra", statement="x"), None),
        (hyp(cat="capacity", statement="x"), None),
        (hyp(cat="code_bug", statement="The job runner stalled and stopped claiming jobs"), None),
        (hyp(cat="dependency", statement="Process memory grows until OOM"), None),
        (hyp(cat="deploy", statement="the latest deploy broke chat"), "irrelevant_action"),
    ],
)
def test_relevance_restart(h: HypothesisView, expected: str | None) -> None:
    assert code(relevance.check, ctx("restart_service", {}, hypotheses=(h,))) == expected


def test_relevance_other_actions_pass() -> None:
    assert code(relevance.check, ctx("flush_cache", {"namespace": "answers"}, hypotheses=())) is None


# ---------------------------------------------------------------- single flight
def test_single_flight() -> None:
    assert code(single_flight.check, ctx()) is None
    assert code(single_flight.check, ctx(pending_proposals=("p1",))) == "pending_exists"
    assert code(single_flight.check, ctx(pending_proposals=("p1",), exclude_proposal_id="p1")) is None


# ---------------------------------------------------------------- all together
def test_evaluate_returns_every_reason() -> None:
    c = ctx(
        env_actions_enabled=False,
        hypotheses=(hyp(conf=0.5),),
        executed_at=(NOW - timedelta(minutes=1),),
        pending_proposals=("p9",),
    )
    result = evaluate(c)
    assert not result.allowed
    assert result.reasons == ["actions_disabled", "insufficient_evidence", "cooldown", "pending_exists"]
    assert set(result.details) == set(result.reasons)


def test_evaluate_allows_valid_rollback() -> None:
    result = evaluate(ctx())
    assert result.allowed and result.reasons == []


def test_sha_matches() -> None:
    assert sha_matches("deploy abcdef1 broke it", "abcdef1234567")
    assert not sha_matches("abc", "abcdef1234")
    assert not sha_matches(None, "abcdef1234")
    assert not sha_matches("xabcdef1234", "abcdef1234")  # inside a longer word


def test_param_models_are_exhaustive() -> None:
    from app.triage.contracts import ActionName

    assert set(P.MODELS) == set(ActionName)
    assert P.action_name("nope") is None
