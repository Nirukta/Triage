"""`make seed`: demo users, the demo corpus and the knowledge index.

    uv run python -m app.seed [--corpus data/corpus]

- Quill: the shared demo account (`QUILL_DEMO_ACCOUNT`, used by loadgen) owns the corpus. Each
  file in `data/corpus/` is stored and queued for ingestion unless a document with the same
  title already exists, so the command is safe to repeat. The running app's job runner does the
  parsing and embedding.
- Triage: the admin from `TRIAGE_ADMIN_GITHUB_LOGIN` (role admin) and `benchmark-bot` (role
  viewer; it may approve only through the benchmark channel during an eval run).
- Replays: `replays/*.json` are loaded as replay seeds (idempotent; `make seed-replays ARGS=--replace`
  reloads them).
- Knowledge: runbooks and the architecture note are (re)indexed.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.db import database_url, make_engine, system_scope
from app.common.ids import new_id
from app.common.llm import LLMClient, PostgresBudgetStore, PriceTable
from app.common.settings import DatabaseSettings, LLMSettings
from app.quill import service as quill_service
from app.quill.ingest import enqueue_ingest
from app.quill.parsing import MAX_BYTES, sniff_mime
from app.quill.settings import QuillSettings
from app.triage.approvals import BENCHMARK_BOT
from app.triage.settings import TriageSettings

CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus"
REPLAYS = Path(__file__).resolve().parents[1] / "replays"
SUFFIXES = {".md", ".txt", ".pdf", ".docx"}


def corpus_files(corpus: Path) -> list[Path]:
    return sorted(
        p for p in corpus.iterdir() if p.suffix.lower() in SUFFIXES and p.stat().st_size <= MAX_BYTES
    )


async def seed_corpus(engine: AsyncEngine, account: str, corpus: Path) -> tuple[int, int]:
    files = corpus_files(corpus)
    added = skipped = 0
    async with engine.begin() as conn:
        await system_scope(conn)
        user_id = await quill_service.upsert_user(conn, account, None, False)
        existing = {
            str(r[0])
            for r in await conn.execute(
                text("SELECT title FROM quill.documents WHERE user_id = :u"), {"u": user_id}
            )
        }
        for path in files:
            if path.stem in existing:
                skipped += 1
                continue
            data = path.read_bytes()
            doc = await quill_service.create_document(
                conn, user_id, path.stem, sniff_mime(data, path.name), data, ["demo"]
            )
            await enqueue_ingest(conn, doc.id, reason="seed")
            added += 1
    return added, skipped


async def seed_triage_users(engine: AsyncEngine, admin_login: str | None) -> list[str]:
    # GitHub logins are case-insensitive but sign-in stores them as GitHub spells them, so an
    # existing user is matched without regard to case (no second "nirukta" next to "Nirukta").
    users = [(BENCHMARK_BOT, "viewer")]
    if admin_login and admin_login.strip():
        users.append((admin_login.strip(), "admin"))
    async with engine.begin() as conn:
        for login, role in users:
            await conn.execute(
                text(
                    "INSERT INTO triage.users (id, github_login, role) "
                    "SELECT :id, :l, :r WHERE NOT EXISTS "
                    "(SELECT 1 FROM triage.users WHERE lower(github_login) = lower(:l)) "
                    "ON CONFLICT (github_login) DO NOTHING"
                ),
                {"id": new_id(), "l": login, "r": role},
            )
            if role == "admin":
                await conn.execute(
                    text("UPDATE triage.users SET role = 'admin' WHERE lower(github_login) = lower(:l)"),
                    {"l": login},
                )
    return [u for u, _ in users]


async def main(corpus: Path, index: bool, seeds: dict[str, dict[str, Any]] | None = None) -> None:
    engine = make_engine(database_url(DatabaseSettings()))
    try:
        added, skipped = await seed_corpus(engine, QuillSettings().quill_demo_account, corpus)
        print(f"corpus: {added} documents queued for ingestion, {skipped} already present")
        users = await seed_triage_users(engine, TriageSettings().triage_admin_github_login)
        print(f"triage users: {', '.join(users)}")
        if seeds:
            from app.replays import load_seeds

            loaded = await load_seeds(engine, seeds, replace=False)
            print(
                f"replays: {len(loaded)} seed file(s): "
                + (", ".join(f"{k} {v}" for k, v in loaded.items()) or "none")
            )
        if index:
            from app.triage.knowledge.indexer import index_static

            llm = LLMClient(LLMSettings(), PostgresBudgetStore(engine), PriceTable.load())
            print(f"knowledge: {await index_static(engine, llm)}")
        print("Ingestion runs in the app's job runner: start the app (make dev) to process the queue.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, default=CORPUS)
    parser.add_argument("--no-index", action="store_true", help="skip the knowledge index")
    parser.add_argument("--no-replays", action="store_true", help="skip loading replays/*.json")
    args = parser.parse_args()
    replay_seeds = None
    if not args.no_replays and REPLAYS.is_dir():
        from app.replays import read_seeds

        replay_seeds = read_seeds(REPLAYS)
    asyncio.run(main(args.corpus, not args.no_index, replay_seeds))
