"""Retrieval recall@k on the labelled runbook queries (`queries.jsonl`); target ≥ 0.8 at k = 4.

    uv run python -m eval.knowledge.recall [--k 4]

A query counts as recalled when any of its relevant items is in the top k.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from app.common.db import database_url, make_engine
from app.common.llm import LLMClient, PostgresBudgetStore, PriceTable
from app.common.settings import DatabaseSettings, LLMSettings
from app.triage.knowledge.indexer import index_static
from app.triage.knowledge.reranker import Reranker
from app.triage.knowledge.retriever import Knowledge

QUERIES = Path(__file__).with_name("queries.jsonl")
TARGET = 0.8


def load() -> list[dict[str, object]]:
    return [json.loads(line) for line in QUERIES.read_text(encoding="utf-8").splitlines() if line.strip()]


async def main(k: int) -> float:
    settings = LLMSettings()
    engine = make_engine(database_url(DatabaseSettings()))
    llm = LLMClient(settings, PostgresBudgetStore(engine), PriceTable.load())
    key = settings.nvidia_api_key.get_secret_value() if settings.nvidia_api_key else None
    knowledge = Knowledge(engine, llm, Reranker(settings.llm_model_rerank, key))
    try:
        await index_static(engine, llm)
        hits = 0
        queries = load()
        for q in queries:
            found = [h.id for h in await knowledge.search_runbooks(str(q["query"]), k)]
            ok = any(r in found for r in q["relevant"])  # type: ignore[union-attr]
            hits += ok
            print(
                f"{'ok  ' if ok else 'MISS'} {str(q['query'])[:70]:70} -> {[f.split(':')[1] for f in found]}"
            )
        recall = hits / len(queries)
        print(f"\nrecall@{k} = {recall:.2f} over {len(queries)} queries (target {TARGET})")
        return recall
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--k", type=int, default=4)
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(main(args.k)) >= TARGET else 1)
