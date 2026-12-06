"""`relevance`: the action's target relates to a supported hypothesis (reason `irrelevant_action`).

- `rollback_deploy` needs a `deploy` or `code_bug` hypothesis whose `change_ref` names a deploy
  made after the rollback target (the target precedes the suspect change, so rolling back to it
  removes that change).
- `revert_config` needs a `config` or `prompt` hypothesis whose `change_ref` names the key.
- `restart_service` needs a hypothesis about the job runner, process memory or the whole service.
- The spec sets no target rule for the other actions; they pass here and still need `grounding`.
"""

from __future__ import annotations

import re

from app.triage.executor.policies.context import Failure, HypothesisView, PolicyContext, sha_matches

RESTART_CATEGORIES = frozenset({"infra", "capacity"})
RESTART_WORDS = re.compile(
    r"\b(runner|worker|job queue|jobs?|stall\w*|stuck|memory|leak\w*|oom|process|restart\w*|"
    r"whole service|service is down|unresponsive|hang\w*)\b",
    re.IGNORECASE,
)


def _supported(ctx: PolicyContext) -> list[HypothesisView]:
    return [h for h in ctx.hypotheses if h.status == "supported"]


def _rollback(ctx: PolicyContext, hyps: list[HypothesisView]) -> bool:
    sha = str(ctx.params.get("sha", ""))
    target = [i for i, d in enumerate(ctx.deploys) if sha_matches(sha, d.sha)]
    if not target:
        return False
    after = ctx.deploys[max(target) + 1 :]
    for h in hyps:
        if h.category not in ("deploy", "code_bug"):
            continue
        if any(sha_matches(h.change_ref, d.sha) for d in after):
            return True
    return False


def _revert(ctx: PolicyContext, hyps: list[HypothesisView]) -> bool:
    key = str(ctx.params.get("key", ""))
    return bool(key) and any(
        h.category in ("config", "prompt") and h.change_ref is not None and key in h.change_ref for h in hyps
    )


def _restart(hyps: list[HypothesisView]) -> bool:
    return any(h.category in RESTART_CATEGORIES or RESTART_WORDS.search(h.statement) for h in hyps)


def check(ctx: PolicyContext) -> Failure | None:
    hyps = _supported(ctx)
    if ctx.action == "rollback_deploy" and not _rollback(ctx, hyps):
        return Failure(
            "irrelevant_action",
            "no supported deploy/code_bug hypothesis names a deploy made after the rollback target",
        )
    if ctx.action == "revert_config" and not _revert(ctx, hyps):
        return Failure("irrelevant_action", "no supported config/prompt hypothesis names this config key")
    if ctx.action == "restart_service" and not _restart(hyps):
        return Failure(
            "irrelevant_action", "no supported hypothesis about the job runner, process memory or the service"
        )
    return None
