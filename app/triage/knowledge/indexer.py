# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""Indexes runbooks and the architecture note into `triage.memory_items`, and writes one memory
item per reviewed incident (spec section 7, `POST /incidents/{id}/postmortem/review`).

Run `python -m app.triage.knowledge.indexer` to (re)index; the app also indexes at startup.
Unchanged files are skipped (their SHA-256 is kept in `payload.sha256`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.llm import LLMCallError, LLMClient
from app.common.logging import get_logger
from app.quill.rag.retrieval import vector_literal
from app.triage.knowledge.retriever import EMBED_ALIAS

log = get_logger(__name__)

HERE = Path(__file__).resolve().parent
RUNBOOKS = HERE / "runbooks"
ARCHITECTURE = HERE / "architecture.md"
POSTMORTEM_CHARS = 4000


@dataclass(frozen=True)
class Doc:
    id: str
    kind: str
    title: str
    text: str
    payload: dict[str, Any]
    scenario_family: str | None = None


def title_of(markdown: str, fallback: str) -> str:
    for line in markdown.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def static_docs() -> list[Doc]:
    docs: list[Doc] = []
    for path in sorted(RUNBOOKS.glob("*.md")):
        body = path.read_text(encoding="utf-8")
        docs.append(
            Doc(f"runbook:{path.stem}", "runbook", title_of(body, path.stem), body, {"file": path.name})
        )
    if ARCHITECTURE.is_file():
        body = ARCHITECTURE.read_text(encoding="utf-8")
        docs.append(Doc("architecture:overview", "architecture", title_of(body, "Architecture"), body, {}))
    return docs


def sha(doc: Doc) -> str:
    return hashlib.sha256(f"{doc.title}\n{doc.text}".encode()).hexdigest()


async def embed_docs(llm: LLMClient, docs: list[Doc]) -> list[tuple[Doc, list[float]]]:
    """Embed in one call; if the provider rejects the batch, embed one by one and skip rejects
    (the hosted endpoint screens content and refuses some passages with 422)."""
    inputs = [f"{d.title}\n\n{d.text}" for d in docs]
    try:
        vectors = (await llm.embed(EMBED_ALIAS, inputs, input_type="passage")).vectors
        return list(zip(docs, vectors, strict=True))
    except LLMCallError:
        if len(docs) == 1:
            raise
    out: list[tuple[Doc, list[float]]] = []
    for doc, one in zip(docs, inputs, strict=True):
        try:
            out.append((doc, (await llm.embed(EMBED_ALIAS, [one], input_type="passage")).vectors[0]))
        except LLMCallError as exc:
            log.warning("knowledge_doc_rejected", doc_id=doc.id, error_type=type(exc.__cause__).__name__)
    return out


async def upsert(engine: AsyncEngine, llm: LLMClient, docs: list[Doc]) -> int:
    if not docs:
        return 0
    embedded = await embed_docs(llm, docs)
    async with engine.begin() as conn:
        for doc, vec in embedded:
            await conn.execute(
                text(
                    "INSERT INTO triage.memory_items (id, kind, title, text, payload, scenario_family, embedding) "
                    "VALUES (:id, :k, :t, :x, CAST(:p AS JSONB), :f, CAST(:e AS vector)) "
                    "ON CONFLICT (id) DO UPDATE SET kind = :k, title = :t, text = :x, payload = CAST(:p AS JSONB), "
                    "scenario_family = :f, embedding = CAST(:e AS vector)"
                ),
                {
                    "id": doc.id,
                    "k": doc.kind,
                    "t": doc.title,
                    "x": doc.text,
                    "p": json.dumps({**doc.payload, "sha256": sha(doc)}, default=str),
                    "f": doc.scenario_family,
                    "e": vector_literal(vec),
                },
            )
    return len(embedded)


async def index_static(engine: AsyncEngine, llm: LLMClient) -> dict[str, int]:
    """Embed new or changed runbooks; delete runbooks whose file is gone."""
    docs = static_docs()
    async with engine.connect() as conn:
        stored = {
            str(r[0]): str(r[1])
            for r in await conn.execute(
                text(
                    "SELECT id, payload->>'sha256' FROM triage.memory_items WHERE kind IN ('runbook', 'architecture')"
                )
            )
        }
    changed = [d for d in docs if stored.get(d.id) != sha(d)]
    gone = sorted(set(stored) - {d.id for d in docs})
    indexed = 0
    for i in range(0, len(changed), 8):
        indexed += await upsert(engine, llm, changed[i : i + 8])
    if gone:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM triage.memory_items WHERE id = ANY(:ids)"), {"ids": gone})
    result = {
        "indexed": indexed,
        "rejected": len(changed) - indexed,
        "unchanged": len(docs) - len(changed),
        "deleted": len(gone),
    }
    log.info("knowledge_indexed", **result)
    return result


def incident_text(incident: dict[str, Any], markdown: str) -> str:
    decision = incident.get("decision") or {}
    ranked = decision.get("ranked") or []
    top = ranked[0] if ranked else {}
    proposal = decision.get("proposal") or {}
    lines = [
        f"Incident {incident.get('human_id')}: {incident.get('title')}",
        f"Outcome: {decision.get('outcome', 'unknown')}. {decision.get('summary', '')}",
    ]
    if top:
        lines.append(
            f"Root cause ({top.get('category')}, {top.get('component')}): {top.get('statement')} "
            f"[change: {top.get('change_ref') or 'none'}]"
        )
    if proposal:
        lines.append(f"Action: {proposal.get('action')} {json.dumps(proposal.get('params') or {})}")
    elif decision.get("no_action_reason"):
        lines.append(f"No action: {decision['no_action_reason']}")
    lines.extend(["", markdown[:POSTMORTEM_CHARS]])
    return "\n".join(lines)


async def scenario_family(engine: AsyncEngine, incident_id: str) -> str | None:
    async with engine.connect() as conn:
        found = await conn.scalar(
            text("SELECT scenario FROM triage.eval_results WHERE incident_id = :i LIMIT 1"),
            {"i": incident_id},
        )
    return str(found) if found else None


async def write_incident_memory(
    engine: AsyncEngine, llm: LLMClient, incident: dict[str, Any], markdown: str
) -> str:
    """The reviewed incident as a memory item (re-reviewing updates it); returns its ID."""
    iid = str(incident["id"])
    decision = incident.get("decision") or {}
    top = (decision.get("ranked") or [{}])[0]
    doc = Doc(
        id=f"incident:{iid}",
        kind="incident",
        title=f"{incident.get('human_id')}: {incident.get('title')}",
        text=incident_text(incident, markdown),
        payload={
            "incident_id": iid,
            "human_id": incident.get("human_id"),
            "outcome": decision.get("outcome"),
            "category": top.get("category"),
            "action": (decision.get("proposal") or {}).get("action"),
        },
        scenario_family=await scenario_family(engine, iid),
    )
    await upsert(engine, llm, [doc])
    log.info("incident_memory_written", outcome=decision.get("outcome"))
    return doc.id


async def _main() -> None:
    from app.common.db import database_url, make_engine
    from app.common.llm import PostgresBudgetStore, PriceTable
    from app.common.settings import DatabaseSettings, LLMSettings

    engine = make_engine(database_url(DatabaseSettings()))
    llm = LLMClient(LLMSettings(), PostgresBudgetStore(engine), PriceTable.load())
    try:
        print(await index_static(engine, llm))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
