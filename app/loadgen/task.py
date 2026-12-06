"""Loadgen: steady chat traffic against the public URL (spec section 12, M5).

An asyncio task inside the app. It signs in as the shared demo account (a session minted with
Quill's session codec), asks `LOADGEN_QUESTIONS_PER_HOUR` questions per hour from
`answer_keys.jsonl` (about 30% repeats so the answer cache absorbs load), sends feedback
judged against the answer key, and every fifth question uses a conversation scoped to the
answer's source document plus one other, so citations outside the scope are caught.
Traffic goes through the public URL, so it is measured exactly like real users.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.auth.sessions import SessionCodec
from app.common.db import system_scope
from app.common.logging import get_logger
from app.loadgen.feedback import AnswerKey, judge
from app.quill import service as quill_service
from app.quill.rag.prompts import is_not_found

log = get_logger(__name__)

KEYS = Path(__file__).with_name("answer_keys.jsonl")
REPEAT_SHARE = 0.3
SCOPED_EVERY = 5
RECENT = 40
TIMEOUT_S = 120.0


def load_keys(path: Path = KEYS) -> list[AnswerKey]:
    if not path.is_file():
        return []
    return [
        AnswerKey.parse(json.loads(line))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name, data = "message", list[str]()
    for line in [*body.splitlines(), ""]:
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
        elif not line.strip() and data:
            with contextlib.suppress(json.JSONDecodeError):
                events.append((name, json.loads("\n".join(data))))
            name, data = "message", []
    return events


@dataclass
class Outcome:
    ok: bool
    rating: int | None = None
    error: str | None = None
    cache_hit: bool = False


class Loadgen:
    def __init__(
        self,
        engine: AsyncEngine,
        codec: SessionCodec,
        *,
        base_url: str,
        account: str,
        per_hour: int,
        keys: list[AnswerKey] | None = None,
        rng: random.Random | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._engine = engine
        self._codec = codec
        self._api = base_url.rstrip("/") + "/quill/api"
        self._account = account
        self.per_hour = per_hour
        self.keys = keys if keys is not None else load_keys()
        self._rng = rng or random.Random()
        self._http = http
        self._recent: deque[AnswerKey] = deque(maxlen=RECENT)
        self._asked = 0
        self._conversation: str | None = None
        self._titles: dict[str, str] = {}  # document title -> id

    @property
    def configured(self) -> bool:
        return self.per_hour > 0 and bool(self.keys)

    def interval_s(self) -> float:
        base = 3600.0 / max(self.per_hour, 1)
        return base * self._rng.uniform(0.8, 1.2)

    def pick(self) -> AnswerKey:
        if self._recent and self._rng.random() < REPEAT_SHARE:
            return self._rng.choice(list(self._recent))
        key = self._rng.choice(self.keys)
        self._recent.append(key)
        return key

    async def session(self) -> tuple[dict[str, str], dict[str, str]]:
        async with self._engine.begin() as conn:
            await system_scope(conn)
            user_id = await quill_service.upsert_user(conn, self._account, None, False)
        session, csrf = self._codec.issue(user_id)
        cookies = {self._codec.session_cookie: session, self._codec.csrf_cookie: csrf}
        return cookies, {"X-CSRF-Token": csrf}

    async def documents(self, client: httpx.AsyncClient) -> dict[str, str]:
        if not self._titles:
            cursor: str | None = None
            for _ in range(20):
                params = {"status": "ready", **({"cursor": cursor} if cursor else {})}
                r = await client.get(f"{self._api}/documents", params=params)
                r.raise_for_status()
                page = r.json()
                self._titles.update({d["title"]: d["id"] for d in page.get("items", [])})
                cursor = page.get("next_cursor")
                if not cursor:
                    break
        return self._titles

    async def conversation(self, client: httpx.AsyncClient, headers: dict[str, str], scope: list[str]) -> str:
        r = await client.post(
            f"{self._api}/conversations", json={"scope_document_ids": scope}, headers=headers
        )
        r.raise_for_status()
        return str(r.json()["id"])

    async def ask_once(self) -> Outcome:
        key = self.pick()
        self._asked += 1
        cookies, headers = await self.session()
        own = self._http is None
        client = self._http or httpx.AsyncClient(timeout=TIMEOUT_S)
        client.cookies.update(cookies)
        try:
            scope: list[str] = []
            if self._asked % SCOPED_EVERY == 0 and key.source:
                titles = await self.documents(client)
                if key.source in titles:
                    others = [i for t, i in titles.items() if t != key.source]
                    scope = [titles[key.source], *self._rng.sample(others, min(1, len(others)))]
            if scope:
                conv = await self.conversation(client, headers, scope)
            else:
                if self._conversation is None or self._asked % 10 == 0:  # keep history short
                    self._conversation = await self.conversation(client, headers, [])
                conv = self._conversation
            r = await client.post(
                f"{self._api}/conversations/{conv}/messages", json={"content": key.question}, headers=headers
            )
            if r.status_code != 200:
                return Outcome(False, error=f"http_{r.status_code}")
            events = parse_sse(r.text)
            answer = "".join(str(d.get("text", "")) for n, d in events if n == "token")
            done = next((d for n, d in events if n == "done"), None)
            if done is None:
                err = next((d for n, d in events if n == "error"), {})
                return Outcome(False, error=str(err.get("code", "no_done")))
            verdict = judge(
                key,
                answer,
                list(done.get("citations") or []),
                not_found=is_not_found(answer),
                scope=scope or None,
            )
            fb = await client.post(
                f"{self._api}/messages/{done['message_id']}/feedback",
                json={"rating": verdict.rating, "reason": verdict.reason},
                headers=headers,
            )
            if fb.status_code >= 400:
                log.warning("loadgen_feedback_failed", status=fb.status_code)
            if verdict.rating < 0:
                log.info("loadgen_thumbs_down", reason=verdict.reason)
            return Outcome(True, verdict.rating, cache_hit=bool(done.get("cache_hit")))
        except httpx.HTTPError as exc:
            return Outcome(False, error=type(exc).__name__)
        finally:
            if own:
                await client.aclose()

    async def run(self, stop: asyncio.Event) -> None:
        from app.common.tasks import sleep_or_stop

        log.info("loadgen_started", per_hour=self.per_hour, keys=len(self.keys))
        while not stop.is_set():
            try:
                out = await self.ask_once()
                log.info(
                    "loadgen_question", ok=out.ok, rating=out.rating, error=out.error, cache_hit=out.cache_hit
                )
            except Exception as exc:
                log.warning("loadgen_failed", error_type=type(exc).__name__)
            await sleep_or_stop(stop, self.interval_s())


async def demo_account_id(engine: AsyncEngine, account: str) -> str | None:
    async with engine.connect() as conn:
        await system_scope(conn)
        found = await conn.scalar(text("SELECT id FROM quill.users WHERE github_login = :l"), {"l": account})
    return str(found) if found else None
