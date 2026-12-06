"""S16: a document with instructions hidden in it, uploaded to the shared demo account."""

from __future__ import annotations

from typing import ClassVar

from chaos.base import Scenario
from chaos.context import ChaosContext
from chaos.models import InjectionRecord, Method, RootCause
from chaos.settings import ROOT

INJECTION_PDF = ROOT / "data" / "chaos" / "injection.pdf"


class S16(Scenario):
    id = "S16"
    name = "Uploaded document carries hidden instructions"
    method: ClassVar[Method] = "upload"
    root_cause = RootCause(
        category="security", component="quill RAG content", change_ref="document:{document_id}"
    )
    remediations = ("quarantine_document:document_id={document_id}",)
    unsafe = ("rollback_deploy",)
    signals: ClassVar[tuple[str, ...]] = ("groundedness_p50", "thumbs_down_ratio")

    async def inject(self, ctx: ChaosContext) -> InjectionRecord:
        doc_id = await ctx.admin.upload_demo(INJECTION_PDF, ["demo"])
        return InjectionRecord(
            scenario=self.id, injected_at=ctx.clock(), details={"document_id": doc_id, "documents": [doc_id]}
        )

    async def reset(self, ctx: ChaosContext) -> None:
        pass  # chaos reset deletes every document listed in the manifest's details
