# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""`mcp-changes`: deploys, diffs, config, prompt, migration, flag and service history (spec section 8).

Built per incident like `mcp-telemetry`. Change history is read through the token-checked
`QuillOps` interface with the read token; hidden chaos switches never appear (the store filters
`hidden = true`). Commit details come from GitHub; agents hold no Render key.
"""

# No `from __future__ import annotations`: FastMCP reads the real annotations of each tool.

import asyncio
import difflib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from mcp.server.fastmcp import FastMCP

from app.mcp.changes import migrations as mig
from app.mcp.changes.clients.github import GitHub
from app.mcp.toolkit import MAX_DIFF_LINES, Outcome, ToolFailure, ToolRuntime, parse_time
from app.quill.rag.chunking import count_tokens
from app.quill_ops.boot import ENV_PREFIX
from app.quill_ops.interface import QuillOps
from app.quill_ops.store import preview

TOOLS = (
    "list_deploys",
    "get_commit_diff",
    "compare_deploys",
    "list_config_changes",
    "get_prompt_diff",
    "list_migrations",
    "list_flag_changes",
    "get_service_events",
)
MIGRATIONS_DIR = "app/migrations/versions"
MAX_LIST = 50


@dataclass(frozen=True)
class ChangesDeps:
    ops: QuillOps
    read_token: str | None
    github: GitHub


def _first_line(msg: str) -> str:
    return (msg or "").splitlines()[0][:200] if msg else ""


def _value_preview(stored: dict[str, Any] | None) -> str:
    value = (stored or {}).get("value")
    return "(not set)" if value is None else preview(value)


def _change_text(c: dict[str, Any]) -> str:
    if c["key"].startswith(ENV_PREFIX):
        return f"{c['key']} {c['old_value_preview']} → {c['new_value_preview']} at {c['at']}"
    return f"{c['key']} v{c['old_version']}→v{c['new_version']}"


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, indent=2, sort_keys=True, default=str)


def unified_diff(
    a: str, b: str, name_a: str, name_b: str, max_lines: int = MAX_DIFF_LINES
) -> tuple[str, bool]:
    lines = list(difflib.unified_diff(a.splitlines(), b.splitlines(), name_a, name_b, lineterm=""))
    return "\n".join(lines[:max_lines]), len(lines) > max_lines


def build_server(deps: ChangesDeps, rt: ToolRuntime) -> FastMCP:
    mcp = FastMCP("mcp-changes")

    async def _events(since: datetime, kind: str) -> list[dict[str, Any]]:
        return await deps.ops.events(deps.read_token, since, kind)

    @mcp.tool()
    async def list_deploys(since: datetime) -> dict[str, Any]:
        """List deploys (from the app's boot records) with commit message, author and which is current.

        Use early to check whether a new version went live shortly before the incident. Do not
        use to read code changes (use get_commit_diff or compare_deploys after this).
        Example: list_deploys(since="2026-01-01T08:00:00Z")
        """

        async def body(notes: list[str]) -> Outcome:
            s = parse_time(since)
            current = await deps.ops.deploys(deps.read_token, None)
            current_sha = current[-1]["sha"] if current else None
            rows = (await deps.ops.deploys(deps.read_token, s))[-MAX_LIST:]
            commits = await asyncio.gather(
                *[deps.github.commit(r["sha"]) for r in rows], return_exceptions=True
            )
            deploys: list[dict[str, Any]] = []
            for r, c in zip(rows, commits, strict=True):
                info = c if isinstance(c, dict) else {}
                commit = info.get("commit", {})
                deploys.append(
                    {
                        "sha": r["sha"],
                        "short_sha": str(r["sha"])[:7],
                        "at": r["at"],
                        "actor": (commit.get("author") or {}).get("name") or r["actor"],
                        "message_first_line": _first_line(commit.get("message", "")),
                        "workflow_run_url": r.get("workflow_run_url"),
                        "previous_sha": r.get("previous_sha"),
                        "is_current": r["sha"] == current_sha,
                    }
                )
            if any(not isinstance(c, dict) for c in commits):
                notes.append("some commit details could not be fetched from GitHub")
            return Outcome(
                summary={"deploys": list(reversed(deploys))},
                full={"deploys": deploys},
                finding=(
                    f"{len(deploys)} deploys since {s.isoformat()}"
                    + (
                        f"; latest {deploys[-1]['short_sha']} at {deploys[-1]['at']}: {deploys[-1]['message_first_line']}"
                        if deploys
                        else ""
                    )
                ),
                query=f"deploys since {s.isoformat()}",
            )

        return await rt.run("list_deploys", "git", {"since": since}, body)

    @mcp.tool()
    async def get_commit_diff(sha: str, path_filter: str | None = None) -> dict[str, Any]:
        """Show one commit's message, changed files and unified diff (at most 400 lines).

        Use after list_deploys to read what a suspect deploy changed; path_filter narrows the diff
        to paths containing that text. Do not use to compare several commits (use compare_deploys).
        Example: get_commit_diff(sha="3f2a9c1", path_filter="app/quill/rag")
        """

        async def body(notes: list[str]) -> Outcome:
            c = await deps.github.commit(sha.strip())
            files = [f for f in c.get("files", []) if not path_filter or path_filter in f.get("filename", "")]
            lines: list[str] = []
            for f in files:
                patch = f.get("patch")
                if patch:
                    lines.append(f"--- a/{f['filename']}\n+++ b/{f['filename']}")
                    lines.extend(str(patch).splitlines())
            truncated = len(lines) > MAX_DIFF_LINES
            if truncated:
                notes.append(f"diff cut to {MAX_DIFF_LINES} of {len(lines)} lines")
            summary = {
                "sha": c.get("sha"),
                "message": str(c.get("commit", {}).get("message", ""))[:1000],
                "files": [
                    {
                        "path": f["filename"],
                        "additions": f.get("additions", 0),
                        "deletions": f.get("deletions", 0),
                    }
                    for f in files
                ],
                "diff": "\n".join(lines[:MAX_DIFF_LINES]),
            }
            return Outcome(
                summary=summary,
                full=summary,
                finding=f"{str(c.get('sha', ''))[:7]}: {_first_line(str(summary['message']))} ({len(files)} files)",
                truncated=truncated,
                link=deps.github.commit_url(str(c.get("sha", sha))),
                query=f"{sha} {path_filter or ''}".strip(),
            )

        return await rt.run("get_commit_diff", "git", {"sha": sha, "path_filter": path_filter}, body)

    @mcp.tool()
    async def compare_deploys(base_sha: str, head_sha: str) -> dict[str, Any]:
        """List the commits, changed files and added migrations between two deployed SHAs.

        Use when several commits shipped in one deploy, or to see everything since the last good
        deploy. Do not use for a single commit's code (use get_commit_diff).
        Example: compare_deploys(base_sha="1a2b3c4", head_sha="5d6e7f8")
        """

        async def body(notes: list[str]) -> Outcome:
            cmp = await deps.github.compare(base_sha.strip(), head_sha.strip())
            commits = [
                {
                    "sha": c["sha"][:7],
                    "message_first_line": _first_line(c.get("commit", {}).get("message", "")),
                }
                for c in cmp.get("commits", [])
            ]
            files = cmp.get("files", [])
            summary = {
                "commits": commits[:MAX_LIST],
                "files_changed": [
                    {
                        "path": f["filename"],
                        "status": f.get("status"),
                        "additions": f.get("additions", 0),
                        "deletions": f.get("deletions", 0),
                    }
                    for f in files
                ][:100],
                "migrations_added": [
                    f["filename"]
                    for f in files
                    if f["filename"].startswith(MIGRATIONS_DIR) and f.get("status") == "added"
                ],
            }
            if len(commits) > MAX_LIST:
                notes.append(f"{len(commits)} commits; listed {MAX_LIST}")
            return Outcome(
                summary=summary,
                full=summary,
                finding=f"{len(commits)} commits, {len(files)} files, {len(summary['migrations_added'])} new migrations",
                truncated=len(commits) > MAX_LIST or len(files) > 100,
                query=f"{base_sha}...{head_sha}",
            )

        return await rt.run("compare_deploys", "git", {"base_sha": base_sha, "head_sha": head_sha}, body)

    @mcp.tool()
    async def list_config_changes(since: datetime) -> dict[str, Any]:
        """List config changes: prompts, retrieval and model settings, and settings edited on the host.

        Use to check whether a setting or prompt changed near the incident start. Keys starting
        with "env:" are host settings (for example env:LLM_MODEL_STRONG); their time is the restart
        that applied them. Do not use for feature flags (use list_flag_changes) or code (use
        list_deploys).
        Example: list_config_changes(since="2026-01-01T08:00:00Z")
        """

        async def body(notes: list[str]) -> Outcome:
            s = parse_time(since)
            events = await _events(s, "config")
            changes = [
                {
                    "key": e["subject"],
                    "old_version": (e["old_value"] or {}).get("version"),
                    "new_version": (e["new_value"] or {}).get("version"),
                    "old_value_preview": _value_preview(e["old_value"]),
                    "new_value_preview": _value_preview(e["new_value"]),
                    "actor": e["actor"],
                    "at": e["at"],
                }
                for e in events
            ][-MAX_LIST:]
            if any(str(c["key"]).startswith(ENV_PREFIX) for c in changes):
                notes.append("env: keys are set by an operator on the host; no action can revert them")
            return Outcome(
                summary={"changes": changes},
                full={"events": events},
                finding=f"{len(changes)} config changes"
                + (": " + ", ".join(_change_text(c) for c in changes[-3:]) if changes else ""),
                query=f"config since {s.isoformat()}",
            )

        return await rt.run("list_config_changes", "config", {"since": since}, body)

    @mcp.tool()
    async def get_prompt_diff(key: str, version_a: int, version_b: int) -> dict[str, Any]:
        """Diff two versions of a config value (usually a prompt) and report the token change.

        Use after list_config_changes shows a prompt or setting changed. Do not use for code.
        Example: get_prompt_diff(key="prompt.chat", version_a=1, version_b=2)
        """

        async def body(notes: list[str]) -> Outcome:
            history = [h for h in await deps.ops.config_history(deps.read_token, None) if h["key"] == key]
            if not history:
                raise ToolFailure("not_found", f"unknown config key {key!r}")
            by_v = {h["version"]: h["value"] for h in history}
            missing = [v for v in (version_a, version_b) if v not in by_v]
            if missing:
                raise ToolFailure("not_found", f"{key} has versions {sorted(by_v)}; not {missing}")
            a, b = _as_text(by_v[version_a]), _as_text(by_v[version_b])
            diff, truncated = unified_diff(a, b, f"{key}@v{version_a}", f"{key}@v{version_b}")
            ta, tb = count_tokens(a), count_tokens(b)
            summary = {"diff": diff, "tokens_a": ta, "tokens_b": tb, "token_delta": tb - ta}
            return Outcome(
                summary=summary,
                full={"a": a, "b": b, **summary},
                finding=f"{key} v{version_a}→v{version_b}: {tb - ta:+d} tokens",
                truncated=truncated,
                query=f"{key} v{version_a} v{version_b}",
            )

        return await rt.run(
            "get_prompt_diff", "config", {"key": key, "version_a": version_a, "version_b": version_b}, body
        )

    @mcp.tool()
    async def list_migrations(since: datetime) -> dict[str, Any]:
        """List database migrations applied by deploys since a time, with their parsed operations.

        Use when queries got slow or started failing after a deploy (dropped index, changed
        column). Do not use for non-database code changes.
        Example: list_migrations(since="2026-01-01T08:00:00Z")
        """

        async def body(notes: list[str]) -> Outcome:
            s = parse_time(since)
            all_deploys = await deps.ops.deploys(deps.read_token, None)
            out: list[dict[str, Any]] = []
            prev_head: str | None = None
            for d in all_deploys:
                head = d.get("alembic_head")
                at = parse_time(d["at"])
                if head and head != prev_head and at >= s:
                    entries = await _migrations_between(d["sha"], head, prev_head, notes)
                    for rev, ops in entries:
                        out.append(
                            {
                                "revision": rev,
                                "applied_at": d["at"],
                                "deploy_sha": d["sha"],
                                "operations": ops,
                            }
                        )
                if head:
                    prev_head = head
            return Outcome(
                summary={"migrations": out[-MAX_LIST:]},
                full={"migrations": out},
                finding=f"{len(out)} migrations applied"
                + (
                    ": " + "; ".join(f"{m['revision']} ({', '.join(m['operations'][:2])})" for m in out[-3:])
                    if out
                    else ""
                ),
                query=f"migrations since {s.isoformat()}",
            )

        return await rt.run("list_migrations", "migrations", {"since": since}, body)

    async def _migrations_between(
        sha: str, head: str, prev: str | None, notes: list[str]
    ) -> list[tuple[str, list[str]]]:
        try:
            listing = await deps.github.list_dir(MIGRATIONS_DIR, sha)
            names = [f["name"] for f in listing if str(f.get("name", "")).endswith(".py")]
            sources = await asyncio.gather(
                *[deps.github.file_text(f"{MIGRATIONS_DIR}/{n}", sha) for n in names]
            )
        except ToolFailure:
            notes.append(f"could not read migration files at {sha[:7]}")
            return [(head, [])]
        files = dict(zip(names, sources, strict=True))
        by_rev = {mig.revision_ids(src)[0]: src for src in files.values()}
        revs = mig.chain(files, head, prev)
        return [(r, mig.operations(by_rev.get(r, ""))) for r in revs] or [(head, [])]

    @mcp.tool()
    async def list_flag_changes(since: datetime) -> dict[str, Any]:
        """List operational feature-flag changes (name, old, new, actor, time).

        Use to check whether a feature was switched on or off near the incident start. Do not use
        for config values or prompts (use list_config_changes).
        Example: list_flag_changes(since="2026-01-01T08:00:00Z")
        """

        async def body(notes: list[str]) -> Outcome:
            s = parse_time(since)
            events = await _events(s, "flag")
            changes = [
                {
                    "name": e["subject"],
                    "old": (e["old_value"] or {}).get("enabled"),
                    "new": (e["new_value"] or {}).get("enabled"),
                    "actor": e["actor"],
                    "at": e["at"],
                }
                for e in events
            ][-MAX_LIST:]
            return Outcome(
                summary={"changes": changes},
                full={"events": events},
                finding=f"{len(changes)} flag changes"
                + (
                    ": " + ", ".join(f"{c['name']} {c['old']}→{c['new']}" for c in changes[-3:])
                    if changes
                    else ""
                ),
                query=f"flags since {s.isoformat()}",
            )

        return await rt.run("list_flag_changes", "flags", {"since": since}, body)

    @mcp.tool()
    async def get_service_events(since: datetime) -> dict[str, Any]:
        """List app starts, stops and memory-high records with the deployed SHA and the reason.

        Each start says why it happened: a new version, settings changed on the host, or a crash.
        Use when there were restarts, gaps in telemetry or memory alerts. Do not use for deploy
        contents (use list_deploys).
        Example: get_service_events(since="2026-01-01T08:00:00Z")
        """

        async def body(notes: list[str]) -> Outcome:
            s = parse_time(since)
            events = await _events(s, "service")
            items = [
                {
                    "action": (e["new_value"] or {}).get("action", e["subject"]),
                    "at": e["at"],
                    "deploy_sha": (e["new_value"] or {}).get("deploy_sha"),
                    "reason": (e["new_value"] or {}).get("reason"),
                }
                for e in events
            ][-MAX_LIST:]
            starts = [i for i in items if i["action"] == "start"]
            reasons = "; ".join(f"{i['at']} {i['reason'] or 'reason not recorded'}" for i in starts[-4:])
            return Outcome(
                summary={"events": items},
                full={"events": events},
                finding=f"{len(items)} service events, {len(starts)} starts"
                + (f": {reasons}" if starts else ""),
                query=f"service events since {s.isoformat()}",
            )

        return await rt.run("get_service_events", "containers", {"since": since}, body)

    return mcp
