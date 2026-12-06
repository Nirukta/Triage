"""Slack bot: cards, throttled thread updates, decisions, and request signatures (SEC-08)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common.errors import Conflict
from app.triage.events import StepEvent
from app.triage.slack_bot import cards
from app.triage.slack_bot.bot import SlackBot, http_router

SECRET = "s" * 32
PROPOSAL = {
    "id": "prop_1",
    "action": "toggle_flag",
    "params": {"name": "debug_logging", "enabled": False},
    "hash": "ab" * 32,
    "risk": "low",
    "rationale": "debug logs <!channel> flood Loki",
    "expires_at": "2026-12-05T12:30:00Z",
}


class FakeApprovals:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    async def decide(self, **kw: Any) -> None:
        self.calls.append(kw)
        if self.error:
            raise self.error


def bot(approvals: Any = None, *, throttle_s: float = 30.0) -> SlackBot:
    return SlackBot(
        None,  # type: ignore[arg-type]
        approvals or FakeApprovals(),  # type: ignore[arg-type]
        bot_token="xoxb-test",
        app_token=None,
        signing_secret=SECRET,
        channel="C1",
        public_url="https://triage.example",
        throttle_s=throttle_s,
    )


def event(step_type: str, content: dict[str, Any], iid: str = "i1") -> StepEvent:
    return StepEvent(1, iid, "orchestrator", step_type, content, None, None, None, datetime.now(UTC))


# ---------------------------------------------------------------- cards
def test_approval_card_carries_full_hash_and_plain_text() -> None:
    summary, blocks = cards.approval_card("i1", PROPOSAL, "https://triage.example/")
    assert "toggle_flag" in summary
    buttons = blocks[-1]["elements"]
    value = json.loads(buttons[0]["value"])
    assert value == {"incident_id": "i1", "proposal_id": "prop_1", "hash": PROPOSAL["hash"]}
    assert buttons[2]["url"] == "https://triage.example/incidents/i1"
    for b in blocks:  # model text is never rendered as mrkdwn
        if "text" in b:
            assert b["text"]["type"] == "plain_text"


def test_reject_modal_requires_ten_characters() -> None:
    modal = cards.reject_modal("meta")
    assert modal["callback_id"] == cards.REJECT_MODAL and modal["private_metadata"] == "meta"
    assert modal["blocks"][0]["element"]["min_length"] == 10


@pytest.mark.parametrize(
    ("step_type", "content", "expected"),
    [
        ("status", {"status": "investigating"}, "Status: investigating"),
        (
            "hypothesis",
            {"id": "h1", "status": "supported", "confidence": 0.8, "statement": "x"},
            "Hypothesis h1 supported (0.80): x",
        ),
        ("message", {"decision": {"outcome": "diagnosed", "summary": "s"}}, "Decision: diagnosed. s"),
        ("action", {"status": "succeeded", "dry_run": True}, "Action succeeded (dry run)"),
        ("verification", {"verdict": "recovered", "reason": "r"}, "Verification: recovered. r"),
        ("approval", {"decision": "approve", "by": "ana"}, "Proposal approve by ana"),
        ("tool_call", {"tool": "query_logs"}, None),
        ("message", {"text": "hi"}, None),
    ],
)
def test_step_text(step_type: str, content: dict[str, Any], expected: str | None) -> None:
    assert cards.step_text(step_type, content) == expected


# ---------------------------------------------------------------- throttling
async def test_updates_are_throttled_but_key_steps_always_post(monkeypatch: pytest.MonkeyPatch) -> None:
    b = bot(throttle_s=60)
    posted: list[str] = []

    async def reply(iid: str, text: str, blocks: Any = None) -> None:
        posted.append(text)

    monkeypatch.setattr(b, "_reply", reply)
    h = {"id": "h1", "status": "open", "statement": "s"}
    assert await b.handle_step(event("hypothesis", h))
    assert not await b.handle_step(event("hypothesis", h))  # throttled
    assert not await b.handle_step(event("hypothesis", h))
    assert await b.handle_step(event("status", {"status": "awaiting_approval"}))  # always
    assert posted[-1].endswith("(+2 more updates in Triage)")
    assert await b.handle_step(event("hypothesis", h, iid="other"))  # per incident
    assert not await b.handle_step(event("tool_call", {}))


def test_on_step_queues_only_known_steps() -> None:
    b = bot()
    b.on_step(event("tool_call", {}))
    b.on_step(event("status", {"status": "x"}))
    assert b._queue.qsize() == 1  # pyright: ignore[reportPrivateUsage]


# ---------------------------------------------------------------- decisions
async def test_decide_maps_the_slack_user(monkeypatch: pytest.MonkeyPatch) -> None:
    approvals = FakeApprovals()
    b = bot(approvals)

    async def user_for(slack_user: str) -> str | None:
        return "u1" if slack_user == "U1" else None

    monkeypatch.setattr(b, "user_for", user_for)
    value = cards.action_value("i1", PROPOSAL)
    assert await b.decide("U1", value, "approve", None) == (True, "approved")
    assert approvals.calls[0]["channel"] == "slack" and approvals.calls[0]["user_id"] == "u1"
    assert approvals.calls[0]["proposal_hash"] == PROPOSAL["hash"]
    ok, msg = await b.decide("U2", value, "approve", None)
    assert not ok and "not linked" in msg
    ok, msg = await b.decide("U1", "not json", "approve", None)
    assert not ok and "out of date" in msg


async def test_decide_reports_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    b = bot(FakeApprovals(Conflict("This proposal was already decided")))

    async def user_for(_: str) -> str:
        return "u1"

    monkeypatch.setattr(b, "user_for", user_for)
    assert await b.decide("U1", cards.action_value("i1", PROPOSAL), "reject", "x" * 12) == (
        False,
        "This proposal was already decided",
    )


async def test_reject_modal_validates_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    approvals = FakeApprovals()
    b = bot(approvals)

    async def user_for(_: str) -> str:
        return "u1"

    updated: list[dict[str, Any]] = []

    async def mark(*args: Any) -> None:
        updated.append({"args": args})

    monkeypatch.setattr(b, "user_for", user_for)
    monkeypatch.setattr(b, "_mark_card", mark)
    meta = json.dumps(
        {"value": cards.action_value("i1", PROPOSAL), "channel": "C1", "ts": "1.2", "summary": "s"}
    )

    def body(reason: str) -> dict[str, Any]:
        values = {cards.REASON_BLOCK: {cards.REASON_INPUT: {"value": reason}}}
        return {"user": {"id": "U1"}, "view": {"private_metadata": meta, "state": {"values": values}}}

    short = await b.on_reject_submit(body("too short"))
    assert short is not None and short["response_action"] == "errors" and approvals.calls == []
    assert await b.on_reject_submit(body("the error rate is from the provider, not the flag")) is None
    assert approvals.calls[0]["decision"] == "reject" and updated


# ---------------------------------------------------------------- signatures (SEC-08)
def signed(body: str, secret: str = SECRET, ts: int | None = None) -> dict[str, str]:
    ts = ts or int(time.time())
    base = f"v0:{ts}:{body}".encode()
    sig = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return {
        "X-Slack-Request-Timestamp": str(ts),
        "X-Slack-Signature": sig,
        "Content-Type": "application/x-www-form-urlencoded",
    }


def client() -> TestClient:
    app = FastAPI()
    app.include_router(http_router(bot()))
    return TestClient(app)


def test_http_events_reject_missing_and_bad_signatures() -> None:
    body = urlencode({"payload": json.dumps({"type": "block_actions"})})
    c = client()
    assert (
        c.post(
            "/api/slack/events", content=body, headers={"Content-Type": "application/x-www-form-urlencoded"}
        ).status_code
        == 401
    )
    assert (
        c.post("/api/slack/events", content=body, headers=signed(body, secret="wrong" * 8)).status_code == 401
    )
    old = int(time.time()) - 3600  # replayed request
    assert c.post("/api/slack/events", content=body, headers=signed(body, ts=old)).status_code == 401


def test_http_events_accept_a_valid_signature() -> None:
    body = "ssl_check=1&token=x"
    assert client().post("/api/slack/events", content=body, headers=signed(body)).status_code == 200
