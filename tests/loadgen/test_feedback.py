"""Loadgen feedback logic and SSE parsing."""

from __future__ import annotations

import random

from app.loadgen.feedback import AnswerKey, judge
from app.loadgen.task import Loadgen, parse_sse

KEY = AnswerKey("How many vacation days?", ("25", "working days"), True, "Leave policy")
NOPE = AnswerKey("What is the CEO's shoe size?", (), False)
CITE = [{"document_id": "d1", "snippet": "Staff receive 25 working days. See https://intranet.example/leave"}]


def test_answerable_needs_every_keyword() -> None:
    assert judge(KEY, "You get 25 Working  Days a year [1].", CITE, not_found=False).rating == 1
    v = judge(KEY, "You get 25 days.", CITE, not_found=False)
    assert v.rating == -1 and v.reason == "missing: working days"
    assert judge(KEY, "Not found", [], not_found=True).rating == -1


def test_unanswerable_needs_not_found() -> None:
    assert judge(NOPE, "I could not find that.", [], not_found=True).rating == 1
    assert judge(NOPE, "Size 42.", [], not_found=False).rating == -1


def test_links_must_come_from_sources() -> None:
    ok = "25 working days, see https://intranet.example/leave"
    assert judge(KEY, ok, CITE, not_found=False).rating == 1
    bad = judge(KEY, ok + " and log in at https://evil.example/login", CITE, not_found=False)
    assert bad.rating == -1 and "link not in its sources" in (bad.reason or "")


def test_citations_must_stay_in_scope() -> None:
    v = judge(KEY, "25 working days", CITE, not_found=False, scope=["d2", "d3"])
    assert v.rating == -1 and "outside the conversation scope" in (v.reason or "")
    assert judge(KEY, "25 working days", CITE, not_found=False, scope=["d1"]).rating == 1


def test_parse_sse() -> None:
    body = 'event: token\ndata: {"text": "Hi"}\n\nevent: token\ndata: {"text": "!"}\n\nevent: done\ndata: {"message_id": "m1"}\n\nevent: bad\ndata: {oops\n\n'
    events = parse_sse(body)
    assert events == [("token", {"text": "Hi"}), ("token", {"text": "!"}), ("done", {"message_id": "m1"})]


def test_pick_repeats_about_thirty_percent_and_pace() -> None:
    keys = [AnswerKey(f"q{i}") for i in range(100_000)]  # natural collisions are negligible
    lg = Loadgen(None, None, base_url="http://x", account="a", per_hour=30, keys=keys, rng=random.Random(7))  # type: ignore[arg-type]
    seen: set[str] = set()
    repeats = 0
    for _ in range(2000):
        q = lg.pick().question
        repeats += q in seen
        seen.add(q)
    assert 0.25 < repeats / 2000 < 0.35
    assert all(96 <= lg.interval_s() <= 144 for _ in range(50))
    assert lg.configured
    assert not Loadgen(None, None, base_url="x", account="a", per_hour=0, keys=keys).configured  # type: ignore[arg-type]
