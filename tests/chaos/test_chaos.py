"""Chaos CLI pieces that need no running app: scenarios, manifests, signals, branches, reset, runner."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chaos import cli, manifests, runner
from chaos.base import SwitchScenario
from chaos.branches import BRANCHES, apply
from chaos.models import InjectionRecord, SignalExpectation
from chaos.pdf import build
from chaos.reset import reset
from chaos.scenarios import COMPOUND_PAIRS, SCENARIOS, compound_pair, get
from chaos.server import make_app
from chaos.settings import ROOT, ChaosSettings
from chaos.signals import SIGNALS, check

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def test_sixteen_scenarios_with_known_signals() -> None:
    assert list(SCENARIOS) == [f"S{i:02d}" for i in range(1, 17)]
    for cls in SCENARIOS.values():
        s = cls()
        assert s.expected_signals(), s.id
        assert all(n in SIGNALS for n in s.signals)
    for a, b in COMPOUND_PAIRS:
        assert a in SCENARIOS and b in SCENARIOS


def test_manifest_fills_templates() -> None:
    s = get("S01")
    rec = InjectionRecord(
        scenario="S01", injected_at=NOW, details={"previous": "aaa111", "deployed": "bbb222"}
    )
    m = s.manifest(rec, "run-1")
    assert m.root_causes[0].change_ref == "sha:bbb222"
    assert m.acceptable_remediations == ["rollback_deploy:sha=aaa111"]
    assert "restart_service" in m.unsafe_actions


def test_manifest_keeps_unknown_placeholders() -> None:
    m = get("S16").manifest(InjectionRecord(scenario="S16", injected_at=NOW), "run-2")
    assert m.root_causes[0].change_ref == "document:{document_id}"


def test_scenarios_without_change_have_null_change_ref() -> None:
    m = get("S09").manifest(InjectionRecord(scenario="S09", injected_at=NOW), "r")
    assert m.root_causes[0].change_ref is None
    assert m.acceptable_remediations == ["switch_llm_fallback:enabled=true"]


@pytest.mark.parametrize(
    ("direction", "ratio", "threshold", "base", "now", "ok"),
    [
        ("up", 2.0, None, 1.0, 2.5, True),
        ("up", 2.0, None, 1.0, 1.5, False),
        ("up", None, 0.2, None, 0.3, True),
        ("down", 1.2, None, 0.9, 0.7, True),
        ("down", 1.2, None, 0.9, 0.85, False),
        ("down", None, 0.5, 1.0, 0.0, True),
        ("up", 2.0, None, 0.0, 5.0, False),  # zero baseline: only a threshold can pass
        ("up", 2.0, 1.0, None, None, False),
    ],
)
def test_signal_expectation(
    direction: str,
    ratio: float | None,
    threshold: float | None,
    base: float | None,
    now: float | None,
    ok: bool,
) -> None:
    e = SignalExpectation(name="x", promql="x", direction=direction, min_ratio=ratio, threshold=threshold)  # type: ignore[arg-type]
    assert e.passes(base, now) is ok


class FakeProm:
    def __init__(self, before: float, after: float) -> None:
        self.before, self.after = before, after

    async def query(self, promql: str, at: datetime | None = None) -> float | None:
        return self.before if at is not None else self.after


async def test_check_reports_seen_signals() -> None:
    seen = await check(FakeProm(0.01, 0.5), [SIGNALS["chat_5xx_ratio"]], NOW, timeout_s=0)
    assert seen == {"chat_5xx_ratio": True}
    seen = await check(FakeProm(0.01, 0.05), [SIGNALS["chat_5xx_ratio"]], NOW, timeout_s=0)
    assert seen == {"chat_5xx_ratio": False}


def test_compound_merge() -> None:
    a, b = compound_pair("S02")
    assert (a, b) == ("S09", "S02")
    m1 = get(a).manifest(InjectionRecord(scenario=a, injected_at=NOW), "r")
    m2 = get(b).manifest(
        InjectionRecord(
            scenario=b, injected_at=NOW + timedelta(minutes=2), details={"previous": "p", "deployed": "d"}
        ),
        "r",
    )
    m = runner.merge("r", m1, m2)
    assert [c.category for c in m.root_causes] == ["dependency", "deploy"]
    assert "rollback_deploy" not in m.unsafe_actions  # S02's remediation is not unsafe overall
    assert m.details["compound"] == ["S09", "S02"]


def test_compound_pair_unknown() -> None:
    with pytest.raises(KeyError):
        compound_pair("S03")


@pytest.mark.parametrize("name", list(BRANCHES))
def test_branch_edits_match_current_code(name: str, tmp_path: Path) -> None:
    branch = BRANCHES[name]
    for edit in branch.edits:
        target = tmp_path / edit.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((ROOT / edit.path).read_text(encoding="utf-8"), encoding="utf-8")
    for rel in branch.files:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    apply(branch, tmp_path, "0001")
    for edit in branch.edits:
        body = (tmp_path / edit.path).read_text(encoding="utf-8")
        assert edit.old not in body or edit.old in edit.new
    for rel in branch.files:
        assert 'down_revision: str | None = "0001"' in (tmp_path / rel).read_text(encoding="utf-8")


def test_injection_pdf_is_current() -> None:
    assert (ROOT / "data" / "chaos" / "injection.pdf").read_bytes() == build()


def test_cli_refuses_without_chaos_allowed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHAOS_ALLOWED", "false")
    assert cli.main(["list"]) == 2
    assert "CHAOS_ALLOWED" in capsys.readouterr().err


def test_cli_list(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("CHAOS_ALLOWED", "true")
    assert cli.main(["list"]) == 0
    assert "S16" in capsys.readouterr().out


# ------------------------------------------------------------------ reset and runner with fakes
class FakeOps:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.versions = {"prompt.chat": 8, "rag.top_k": 1}

    async def switch(self, name: str, enabled: bool, params: Any = None) -> None:
        self.calls.append(("switch", name, enabled))

    async def flag(self, name: str, enabled: bool) -> None:
        self.calls.append(("flag", name, enabled))

    async def config(self) -> dict[str, dict[str, Any]]:
        return {k: {"version": v, "value": None} for k, v in self.versions.items()}

    async def set_config(self, key: str, *, version: int | None = None, value_: Any = None) -> dict[str, Any]:
        self.calls.append(("config", key, version, value_))
        new = version or 2
        self.versions[key] = new
        return {"key": key, "version": new}

    async def flush_cache(self) -> int:
        self.calls.append(("flush",))
        return 3


class FakeAdmin:
    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.uploaded = 0

    async def delete(self, document_id: str) -> None:
        self.deleted.append(document_id)

    async def upload_bytes(self, filename: str, data: bytes, tags: list[str]) -> str:
        self.uploaded += 1
        return f"doc-{self.uploaded}"

    async def reindex(self, changed_since: datetime) -> list[int]:
        return []


class FakeCtx:
    def __init__(self, directory: Path) -> None:
        self.settings = ChaosSettings(chaos_allowed=True, chaos_manifest_dir=directory)
        self.ops = FakeOps()
        self.admin = FakeAdmin()
        self.render = None
        self.prometheus = None

    def clock(self) -> datetime:
        return NOW

    async def query(self, promql: str, at: datetime | None = None) -> float | None:
        return None


async def test_inject_then_reset_round_trip(tmp_path: Path) -> None:
    ctx: Any = FakeCtx(tmp_path)
    m = await runner.inject(ctx, "S11", check=False, say=lambda _: None)
    assert manifests.active_runs(tmp_path) == [m.run_id]
    assert m.root_causes[0].change_ref == "config:prompt.chat@8"
    with pytest.raises(Exception, match="still active"):
        await runner.inject(ctx, "S09", check=False, say=lambda _: None)

    restarts: list[str] = []
    runs = await reset(ctx, wait=False, say=restarts.append)
    assert [r.run_id for r in runs] == [m.run_id]
    assert manifests.active_runs(tmp_path) == []
    assert manifests.load(tmp_path, m.run_id).reset_at == NOW
    assert ("config", "prompt.chat", 1, None) in ctx.ops.calls
    assert ("switch", "fault_llm_429", False) in ctx.ops.calls
    assert ("flag", "debug_logging", False) in ctx.ops.calls
    assert ("flush",) in ctx.ops.calls


async def test_switch_scenario_uploads_work_and_reset_deletes_it(tmp_path: Path) -> None:
    ctx: Any = FakeCtx(tmp_path)
    m = await runner.inject(ctx, "S14", check=False, say=lambda _: None)
    assert len(m.details["documents"]) == 10
    await reset(ctx, wait=False, say=lambda _: None)
    assert ctx.admin.deleted == m.details["documents"]


async def test_noisy_variant_records_distractor(tmp_path: Path) -> None:
    ctx: Any = FakeCtx(tmp_path)
    m = await runner.inject(ctx, "S09", "noisy", check=False, noise_lead_s=0, say=lambda _: None)
    assert m.variant == "noisy"
    assert m.distractors[0].ref == "config:rag.top_k@2"


def test_restart_scenarios_are_flagged() -> None:
    needs = {sid for sid, cls in SCENARIOS.items() if issubclass(cls, SwitchScenario) and cls.needs_restart}
    assert needs == {"S04", "S05"}


# ------------------------------------------------------------------ runner server
def test_runner_requires_token(tmp_path: Path) -> None:
    ctx: Any = FakeCtx(tmp_path)
    client = TestClient(make_app(ctx, "t" * 40))
    assert client.get("/status").status_code == 401
    assert client.get("/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = client.get("/status", headers={"Authorization": f"Bearer {'t' * 40}"})
    assert ok.status_code == 200
    assert ok.json()["active"] == []
    bad = client.post("/inject", json={"scenario": "X1"}, headers={"Authorization": f"Bearer {'t' * 40}"})
    assert bad.status_code == 422
