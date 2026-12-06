"""`allowlist`: the action is an `ActionName` and its params pass their validator.

Reason codes `not_allowlisted` and `bad_params`. Besides the shape checks in `actions/params.py`:
- `rollback_deploy`: the SHA is in deploy history, is not the current deploy, its deploy
  succeeded, and it is one of the two most recent previous deploys (Render's free plan limit);
- `revert_config`: the key exists, the version exists and is not the active one;
- `quarantine_document`: the document exists.
"""

from __future__ import annotations

from app.triage.executor.actions import params as P
from app.triage.executor.policies.context import Failure, PolicyContext, sha_matches

ROLLBACK_REACH = 2


def _bad(detail: str) -> Failure:
    return Failure("bad_params", detail)


def check(ctx: PolicyContext) -> Failure | None:
    name = P.action_name(ctx.action)
    if name is None:
        return Failure("not_allowlisted", f"{ctx.action!r} is not an allowed action")
    try:
        parsed = P.parse(name, ctx.params)
    except ValueError as exc:
        return _bad(str(exc))
    if isinstance(parsed, P.RollbackDeploy):
        return _rollback(ctx, parsed.sha)
    if isinstance(parsed, P.RevertConfig):
        if parsed.key not in ctx.config_keys:
            return _bad(f"unknown config key {parsed.key!r}")
        if parsed.version not in ctx.config_versions.get(parsed.key, ()):
            return _bad(f"{parsed.key} has no version {parsed.version}")
        if ctx.config_active.get(parsed.key) == parsed.version:
            return _bad(f"version {parsed.version} of {parsed.key} is already active")
        return None
    if isinstance(parsed, P.QuarantineDocument) and ctx.document_exists is False:
        return _bad(f"document {parsed.document_id} does not exist")
    return None


def _rollback(ctx: PolicyContext, sha: str) -> Failure | None:
    if not ctx.deploys:
        return _bad("no deploy history")
    positions = [i for i, d in enumerate(ctx.deploys) if sha_matches(sha, d.sha)]
    if not positions:
        return _bad(f"{sha[:12]} is not in deploy history")
    current = len(ctx.deploys) - 1
    if current in positions:
        return _bad(f"{sha[:12]} is the current deploy")
    pos = positions[-1]
    if not ctx.deploy_ok.get(ctx.deploys[pos].sha, True):
        return _bad(f"deploy {sha[:12]} did not succeed")
    if current - pos > ROLLBACK_REACH:
        return _bad(f"{sha[:12]} is older than the {ROLLBACK_REACH} most recent previous deploys")
    return None
