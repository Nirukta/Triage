# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportMissingTypeStubs=false
"""Slack: one thread per incident, throttled updates, the approval card and the reject modal.

- `SlackBot` implements `NotifierPort` (`incident_update`, `approval_request`) and listens to
  every step the `StepEmitter` writes, posting a short line per important step into the
  incident's thread. Status, action, verification, approval and decision lines are always
  posted; other lines (hypotheses) at most once per `throttle_s` per incident.
- Buttons and the reject modal call the same `Approvals.decide()` as the web UI (channel
  `slack`); the Slack user must be mapped to a Triage user (`users.slack_user_id`).
- Transport: Socket Mode (`run_socket`, a background task) needs no public URL. When
  `SLACK_SIGNING_SECRET` is set the same handlers are also served over HTTP at
  `/api/slack/events`, where Bolt verifies the request signature (SEC-08).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Request, Response
from slack_bolt.adapter.fastapi.async_handler import AsyncSlackRequestHandler
from slack_bolt.async_app import AsyncApp
from slack_sdk.web.async_client import AsyncWebClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.errors import DomainError
from app.common.logging import get_logger
from app.triage.api import service
from app.triage.approvals import Approvals
from app.triage.events import StepEvent
from app.triage.slack_bot import cards

log = get_logger(__name__)

THROTTLE_S = 30.0
QUEUE_SIZE = 500


def is_key(event: StepEvent) -> bool:
    return event.step_type in cards.ALWAYS or (
        event.step_type == "message" and isinstance(event.content.get("decision"), dict)
    )


class SlackBot:
    def __init__(
        self,
        engine: AsyncEngine,
        approvals: Approvals,
        *,
        bot_token: str | None,
        app_token: str | None,
        signing_secret: str | None,
        channel: str | None,
        public_url: str,
        client: AsyncWebClient | None = None,
        throttle_s: float = THROTTLE_S,
    ) -> None:
        self._engine = engine
        self._approvals = approvals
        self._bot_token = bot_token
        self._app_token = app_token
        self._signing_secret = signing_secret
        self._channel = channel
        self._public_url = public_url
        self.client = client or AsyncWebClient(token=bot_token)
        self._throttle_s = throttle_s
        self._queue: asyncio.Queue[StepEvent] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._last_post: dict[str, float] = {}
        self._skipped: dict[str, int] = defaultdict(int)
        self._thread_lock = asyncio.Lock()
        self._app: AsyncApp | None = None

    @property
    def configured(self) -> bool:
        return bool(self._bot_token and self._channel)

    @property
    def socket_mode(self) -> bool:
        return self.configured and bool(self._app_token)

    @property
    def http_mode(self) -> bool:
        return self.configured and bool(self._signing_secret)

    # ------------------------------------------------------------ thread
    async def thread(self, incident_id: str) -> tuple[str, str]:
        """The incident's (channel, thread ts), posting the root message the first time."""
        async with self._thread_lock:
            async with self._engine.connect() as conn:
                row = (
                    await conn.execute(
                        text("SELECT channel, ts FROM triage.slack_threads WHERE incident_id = :i"),
                        {"i": incident_id},
                    )
                ).first()
                if row is not None:
                    return str(row[0]), str(row[1])
                incident = await service.get_incident(conn, incident_id)
            fallback, blocks = cards.incident_root(incident, self._public_url)
            resp = await self.client.chat_postMessage(
                channel=str(self._channel), text=fallback, blocks=blocks
            )
            channel, ts = str(resp["channel"]), str(resp["ts"])
            async with self._engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO triage.slack_threads (incident_id, channel, ts) VALUES (:i, :c, :t) "
                        "ON CONFLICT (incident_id) DO NOTHING"
                    ),
                    {"i": str(incident["id"]), "c": channel, "t": ts},
                )
            return channel, ts

    async def _reply(self, incident_id: str, text_: str, blocks: list[dict[str, Any]] | None = None) -> None:
        channel, ts = await self.thread(incident_id)
        await self.client.chat_postMessage(
            channel=channel, thread_ts=ts, text=text_[: cards.MAX_TEXT], blocks=blocks, unfurl_links=False
        )
        async with self._engine.begin() as conn:
            await conn.execute(
                text("UPDATE triage.slack_threads SET last_update_at = now() WHERE incident_id = :i"),
                {"i": incident_id},
            )

    # ------------------------------------------------------------ NotifierPort
    async def incident_update(self, incident_id: str, text: str) -> None:
        if self.configured:
            await self._reply(incident_id, text)

    async def approval_request(self, incident_id: str, proposal: dict[str, Any]) -> None:
        if not self.configured:
            return
        fallback, blocks = cards.approval_card(incident_id, proposal, self._public_url)
        await self._reply(incident_id, fallback, blocks)

    # ------------------------------------------------------------ step listener
    def on_step(self, event: StepEvent) -> None:
        """`StepEmitter` listener: never blocks; drops steps if Slack falls far behind."""
        if not self.configured or cards.step_text(event.step_type, event.content) is None:
            return
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            log.warning("slack_queue_full")

    async def handle_step(self, event: StepEvent) -> bool:
        """Post the step's line unless throttled; returns whether it was posted."""
        line = cards.step_text(event.step_type, event.content)
        if line is None:
            return False
        now = time.monotonic()
        iid = event.incident_id
        if not is_key(event) and now - self._last_post.get(iid, -1e9) < self._throttle_s:
            self._skipped[iid] += 1
            return False
        skipped = self._skipped.pop(iid, 0)
        if skipped:
            line += f"\n(+{skipped} more updates in Triage)"
        await self._reply(iid, line)
        self._last_post[iid] = now
        return True

    async def run_updates(self, stop: asyncio.Event) -> None:
        """Background task: drain the step queue into Slack threads."""
        while not stop.is_set():
            try:
                event = await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except TimeoutError:
                continue
            try:
                await self.handle_step(event)
            except Exception as exc:
                log.warning("slack_update_failed", error_type=type(exc).__name__)

    # ------------------------------------------------------------ approvals
    async def user_for(self, slack_user: str) -> str | None:
        async with self._engine.connect() as conn:
            found = await conn.scalar(
                text("SELECT id FROM triage.users WHERE slack_user_id = :u"), {"u": slack_user}
            )
        return str(found) if found else None

    async def decide(
        self, slack_user: str, value: str, decision: str, reason: str | None
    ) -> tuple[bool, str]:
        """Record the decision; returns (ok, message for the user)."""
        user_id = await self.user_for(slack_user)
        if user_id is None:
            return (
                False,
                "Your Slack user is not linked to a Triage account. Ask an admin to map it in Settings.",
            )
        try:
            v = json.loads(value)
            await self._approvals.decide(
                incident_id=str(v["incident_id"]),
                proposal_id=str(v["proposal_id"]),
                proposal_hash=str(v["hash"]),
                user_id=user_id,
                channel="slack",
                decision="approve" if decision == "approve" else "reject",
                reason=reason,
            )
        except DomainError as exc:
            return False, exc.message
        except (ValueError, KeyError):
            return False, "This button is out of date."
        return True, "approved" if decision == "approve" else "rejected"

    async def _ephemeral(self, body: dict[str, Any], message: str) -> None:
        channel = (body.get("channel") or {}).get("id") or (body.get("container") or {}).get("channel_id")
        user = (body.get("user") or {}).get("id")
        if channel and user:
            await self.client.chat_postEphemeral(channel=channel, user=user, text=message)

    async def _mark_card(
        self, channel: str | None, ts: str | None, summary: str, decision: str, who: str, reason: str | None
    ) -> None:
        if channel and ts:
            await self.client.chat_update(
                channel=channel,
                ts=ts,
                text=summary,
                blocks=cards.decided_card(summary, decision, who, reason),
            )

    async def on_approve(self, body: dict[str, Any]) -> None:
        action = body["actions"][0]
        user = body["user"]["id"]
        ok, message = await self.decide(user, action["value"], "approve", None)
        if not ok:
            await self._ephemeral(body, message)
            return
        msg = body.get("message") or {}
        await self._mark_card(
            (body.get("channel") or {}).get("id"),
            msg.get("ts"),
            str(msg.get("text") or "Proposal"),
            "approve",
            f"<@{user}>",
            None,
        )

    async def on_reject_click(self, body: dict[str, Any]) -> None:
        msg = body.get("message") or {}
        meta = json.dumps(
            {
                "value": body["actions"][0]["value"],
                "channel": (body.get("channel") or {}).get("id"),
                "ts": msg.get("ts"),
                "summary": msg.get("text"),
            }
        )
        await self.client.views_open(trigger_id=body["trigger_id"], view=cards.reject_modal(meta))

    async def on_reject_submit(self, body: dict[str, Any]) -> dict[str, Any] | None:
        """Returns Bolt `ack` kwargs: field errors to show in the modal, or None to close it."""
        view = body["view"]
        reason = str(
            view["state"]["values"][cards.REASON_BLOCK][cards.REASON_INPUT].get("value") or ""
        ).strip()
        if len(reason) < 10:
            return {"response_action": "errors", "errors": {cards.REASON_BLOCK: "At least 10 characters."}}
        meta = json.loads(view["private_metadata"])
        user = body["user"]["id"]
        ok, message = await self.decide(user, meta["value"], "reject", reason)
        if not ok:
            return {"response_action": "errors", "errors": {cards.REASON_BLOCK: message[:150]}}
        await self._mark_card(
            meta.get("channel"),
            meta.get("ts"),
            str(meta.get("summary") or "Proposal"),
            "reject",
            f"<@{user}>",
            reason,
        )
        return None

    # ------------------------------------------------------------ Bolt
    def bolt_app(self) -> AsyncApp:
        if self._app is not None:
            return self._app
        app = AsyncApp(
            client=self.client,
            signing_secret=self._signing_secret or "",
            request_verification_enabled=bool(self._signing_secret),
            process_before_response=True,
        )

        @app.action(cards.APPROVE)
        async def _approve(ack: Any, body: dict[str, Any]) -> None:  # pyright: ignore[reportUnusedFunction]
            await ack()
            await self.on_approve(body)

        @app.action(cards.REJECT)
        async def _reject(ack: Any, body: dict[str, Any]) -> None:  # pyright: ignore[reportUnusedFunction]
            await ack()
            await self.on_reject_click(body)

        @app.view(cards.REJECT_MODAL)
        async def _reject_submit(ack: Any, body: dict[str, Any]) -> None:  # pyright: ignore[reportUnusedFunction]
            result = await self.on_reject_submit(body)
            await (ack(**result) if result else ack())

        @app.action("triage_open")
        @app.action("triage_review")
        async def _link(ack: Any) -> None:  # pyright: ignore[reportUnusedFunction]
            await ack()  # URL buttons still send an action; nothing to do

        self._app = app
        return app

    async def run_socket(self, stop: asyncio.Event) -> None:
        """Background task: Socket Mode connection (no public endpoint needed)."""
        from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

        handler = AsyncSocketModeHandler(self.bolt_app(), str(self._app_token))
        await handler.connect_async()
        log.info("slack_socket_connected")
        try:
            await stop.wait()
        finally:
            await handler.close_async()


def http_router(bot: SlackBot) -> APIRouter:
    """`POST /api/slack/events` for interactivity over HTTP; Bolt rejects bad signatures (401)."""
    router = APIRouter(prefix="/api/slack", tags=["slack"])
    handler = AsyncSlackRequestHandler(bot.bolt_app())

    # Slack calls this, not the web apps, and it exists only when SLACK_SIGNING_SECRET is set:
    # kept out of the OpenAPI documents so the generated client does not depend on local config.
    @router.post("/events", include_in_schema=False)
    async def events(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        return await handler.handle(request)

    return router
