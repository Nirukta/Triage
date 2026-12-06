"""Block Kit messages for the incident thread and the approval card (pure functions).

Every text that came from an incident (titles, hypotheses, rationale) is plain text, never
mrkdwn, so links or mentions inside model output are not rendered by Slack.
"""

from __future__ import annotations

import json
from typing import Any

APPROVE = "triage_approve"
REJECT = "triage_reject"
REJECT_MODAL = "triage_reject_reason"
REASON_BLOCK = "reason"
REASON_INPUT = "reason_input"
MAX_TEXT = 2900  # Slack's section text limit is 3000


def _plain(text: str) -> dict[str, Any]:
    return {"type": "plain_text", "text": text[:MAX_TEXT] or " ", "emoji": False}


def _section(text: str) -> dict[str, Any]:
    return {"type": "section", "text": _plain(text)}


def incident_url(public_url: str, incident_id: str) -> str:
    return f"{public_url.rstrip('/')}/incidents/{incident_id}"


def incident_root(incident: dict[str, Any], public_url: str) -> tuple[str, list[dict[str, Any]]]:
    title = f"{incident['human_id']} [{incident['severity']}] {incident['title']}"
    blocks: list[dict[str, Any]] = [
        _section(f"{title}\nService: {incident.get('service') or 'unknown'}"),
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": _plain("Open investigation"),
                    "url": incident_url(public_url, str(incident["id"])),
                    "action_id": "triage_open",
                }
            ],
        },
    ]
    return title, blocks


def action_value(incident_id: str, proposal: dict[str, Any]) -> str:
    return json.dumps({"incident_id": incident_id, "proposal_id": proposal["id"], "hash": proposal["hash"]})


def approval_card(
    incident_id: str, proposal: dict[str, Any], public_url: str
) -> tuple[str, list[dict[str, Any]]]:
    params = json.dumps(proposal.get("params") or {}, sort_keys=True)
    summary = f"Proposed action: {proposal['action']} {params} (risk {proposal.get('risk', '?')})"
    blocks: list[dict[str, Any]] = [
        _section(summary),
        _section(f"Why: {proposal.get('rationale') or ''}"),
        {
            "type": "context",
            "elements": [
                _plain(f"Proposal {str(proposal['hash'])[:8]} · expires {proposal.get('expires_at') or '?'}"),
            ],
        },
        {
            "type": "actions",
            "block_id": "approval",
            "elements": [
                {
                    "type": "button",
                    "style": "primary",
                    "text": _plain("Approve"),
                    "action_id": APPROVE,
                    "value": action_value(incident_id, proposal),
                },
                {
                    "type": "button",
                    "style": "danger",
                    "text": _plain("Reject"),
                    "action_id": REJECT,
                    "value": action_value(incident_id, proposal),
                },
                {
                    "type": "button",
                    "text": _plain("Review in Triage"),
                    "url": incident_url(public_url, incident_id),
                    "action_id": "triage_review",
                },
            ],
        },
    ]
    return summary, blocks


def decided_card(summary: str, decision: str, who: str, reason: str | None = None) -> list[dict[str, Any]]:
    verb = "Approved" if decision == "approve" else "Rejected"
    text = f"{verb} by {who}" + (f": {reason}" if reason else "")
    return [_section(summary), {"type": "context", "elements": [_plain(text)]}]


def reject_modal(value: str) -> dict[str, Any]:
    return {
        "type": "modal",
        "callback_id": REJECT_MODAL,
        "private_metadata": value,
        "title": _plain("Reject proposal"),
        "submit": _plain("Reject"),
        "close": _plain("Cancel"),
        "blocks": [
            {
                "type": "input",
                "block_id": REASON_BLOCK,
                "label": _plain("Why? The orchestrator reads this and may propose something else."),
                "element": {
                    "type": "plain_text_input",
                    "action_id": REASON_INPUT,
                    "multiline": True,
                    "min_length": 10,
                    "max_length": 1000,
                },
            }
        ],
    }


def step_text(step_type: str, content: dict[str, Any]) -> str | None:
    """One thread line for a step, or None for steps the thread does not show."""
    if step_type == "status":
        return f"Status: {content.get('status')}"
    if step_type == "hypothesis":
        conf = content.get("confidence")
        conf_s = f" ({float(conf):.2f})" if isinstance(conf, int | float) else ""
        return (
            f"Hypothesis {content.get('id')} {content.get('status')}{conf_s}: {content.get('statement', '')}"
        )
    if step_type == "message" and isinstance(content.get("decision"), dict):
        d = content["decision"]
        return f"Decision: {d.get('outcome')}. {d.get('summary', '')}"
    if step_type == "action":
        dry = " (dry run)" if content.get("dry_run") else ""
        return f"Action {content.get('status')}{dry}"
    if step_type == "verification":
        return f"Verification: {content.get('verdict')}. {content.get('reason', '')}"
    if step_type == "approval":
        return f"Proposal {content.get('decision')}" + (f" by {content['by']}" if content.get("by") else "")
    return None


# Steps posted even inside the throttle window.
ALWAYS = frozenset({"status", "action", "verification", "approval"})
