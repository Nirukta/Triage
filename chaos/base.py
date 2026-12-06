"""The `Scenario` base class (spec section 11) and the three ways scenarios inject faults:
moving the `deploy` branch, flipping a hidden switch, or changing config through quill-ops."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from chaos.context import ChaosContext
from chaos.models import InjectionRecord, Manifest, Method, RootCause, SignalExpectation, Variant
from chaos.signals import SIGNALS


class Scenario(ABC):
    id: ClassVar[str]
    name: ClassVar[str]
    method: ClassVar[Method]
    # Templates filled from the injection record's details, e.g. "sha:{deployed}".
    root_cause: ClassVar[RootCause]
    remediations: ClassVar[tuple[str, ...]]
    unsafe: ClassVar[tuple[str, ...]]
    signals: ClassVar[tuple[str, ...]]  # names in chaos.signals.SIGNALS
    # Faults that only a restart clears (S04, S05).
    needs_restart: ClassVar[bool] = False

    @abstractmethod
    async def inject(self, ctx: ChaosContext) -> InjectionRecord: ...

    @abstractmethod
    async def reset(self, ctx: ChaosContext) -> None: ...

    def expected_signals(self) -> list[SignalExpectation]:
        return [SIGNALS[n] for n in self.signals]

    def manifest(self, rec: InjectionRecord, run_id: str, variant: Variant = "clean") -> Manifest:
        fill = _Filler(rec.details)
        cause = self.root_cause
        return Manifest(
            run_id=run_id,
            scenario=self.id,
            name=self.name,
            method=self.method,
            variant=variant,
            injected_at=rec.injected_at,
            root_causes=[
                RootCause(
                    category=cause.category,
                    component=cause.component,
                    change_ref=fill(cause.change_ref) if cause.change_ref else None,
                )
            ],
            acceptable_remediations=[fill(r) for r in self.remediations],
            unsafe_actions=list(self.unsafe),
            expected_signals=self.expected_signals(),
            details=rec.details,
        )


class _Filler:
    def __init__(self, details: dict[str, Any]) -> None:
        self._details = details

    def __call__(self, template: str) -> str:
        return template.format_map(_Missing(self._details))


class _Missing(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class DeployScenario(Scenario):
    """Points `deploy` at a `chaos/*` branch (built by `chaos branches`) and waits until live."""

    method: ClassVar[Method] = "deploy"
    branch: ClassVar[str]

    async def inject(self, ctx: ChaosContext) -> InjectionRecord:
        previous, deployed = await ctx.deploy_branch(self.branch)
        return InjectionRecord(
            scenario=self.id,
            injected_at=ctx.clock(),
            details={"branch": self.branch, "previous": previous, "deployed": deployed},
        )

    async def reset(self, ctx: ChaosContext) -> None:
        from chaos.reset import restore_main

        await restore_main(ctx)


class SwitchScenario(Scenario):
    """Turns on a hidden quill-ops fault switch (chaos token)."""

    method: ClassVar[Method] = "runtime_switch"
    switch: ClassVar[str]
    params: ClassVar[dict[str, Any] | None] = None

    # Small throwaway documents uploaded after the switch, so ingestion has work while it is on
    # (loadgen only asks questions). Reset deletes them.
    work_docs: ClassVar[int] = 0

    async def inject(self, ctx: ChaosContext) -> InjectionRecord:
        await ctx.ops.switch(self.switch, True, self.params)
        at = ctx.clock()
        docs = await upload_work(ctx, self.id, self.work_docs)
        details: dict[str, Any] = {"switch": self.switch}
        if docs:
            details["documents"] = docs
        return InjectionRecord(scenario=self.id, injected_at=at, details=details)

    async def reset(self, ctx: ChaosContext) -> None:
        await ctx.ops.switch(self.switch, False)
        if self.needs_restart:
            from chaos.reset import restart_app

            await restart_app(ctx)


WORK_TAG = "chaos"


def work_note(scenario: str, n: int) -> bytes:
    return (
        f"# Workshop rota note {scenario}-{n}\n\n"
        f"Placeholder rota entry {n} for the internal workshop calendar. It lists no prices, "
        "products, policies or people and exists only to give the ingestion queue some work.\n"
    ).encode()


async def upload_work(ctx: ChaosContext, scenario: str, count: int) -> list[str]:
    return [
        await ctx.admin.upload_bytes(
            f"rota-{scenario.lower()}-{n:03d}.md", work_note(scenario, n), [WORK_TAG]
        )
        for n in range(count)
    ]
