"""`chaos reset` (spec section 11, "Reset"): undo every active run and return to the baseline."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import httpx
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.common.db import database_url
from app.common.settings import DatabaseSettings
from app.quill_ops.baseline import HIDDEN_FLAGS, OPERATIONAL_FLAGS
from chaos import manifests
from chaos.context import ChaosContext, ChaosError
from chaos.models import Manifest
from chaos.settings import ROOT, value
from chaos.signals import BASELINE_LEAD, back_to_baseline

SETTLE_S = 300
Say = Callable[[str], None]


def _print(message: str) -> None:
    print(message, flush=True)


# ------------------------------------------------------------------ restart and rollback
async def restart_app(ctx: ChaosContext, say: Say = _print) -> None:
    """S04 and S05 clear only on restart."""
    if ctx.render is None:
        say("restart: Render is not configured; restart the local app by hand (both faults clear on restart)")
        return
    await ctx.render.restart()
    say("restart: requested on Render")
    await wait_healthy(ctx)


async def wait_healthy(ctx: ChaosContext, timeout_s: float = 600) -> None:
    url = ctx.settings.chaos_target_url.rstrip("/") + "/api/health"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    await asyncio.sleep(20)
    while loop.time() < deadline:
        with contextlib.suppress(httpx.HTTPError):  # the service is restarting
            if (await ctx.http.get(url, timeout=10)).status_code == 200:
                return
        await asyncio.sleep(10)
    raise ChaosError(f"{url} not healthy after {int(timeout_s)} s")


def script_directory(root: Path = ROOT) -> ScriptDirectory:
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "app" / "migrations"))
    return ScriptDirectory.from_config(cfg)


def known_revision(script: ScriptDirectory, revision: str) -> bool:
    try:
        return script.get_revision(revision) is not None
    except Exception:
        return False


async def db_revision(url: str) -> str | None:
    engine = create_async_engine(database_url(DatabaseSettings(database_url=url)), poolclass=NullPool)  # pyright: ignore[reportArgumentType]
    try:
        async with engine.connect() as conn:
            return await conn.scalar(text("SELECT version_num FROM alembic_version"))
    finally:
        await engine.dispose()


def downgrade_in_worktree(sha: str, target: str, url: str, say: Say) -> None:
    """Run the live commit's own migrations to downgrade (this checkout lacks the chaos revision)."""
    tmp = Path(tempfile.mkdtemp(prefix="chaos-downgrade-"))
    git = ["git", "-C", str(ROOT)]
    subprocess.run([*git, "fetch", "--quiet", "origin"], check=True)
    subprocess.run([*git, "worktree", "add", "--detach", str(tmp), sha], check=True)
    try:
        env = {k: v for k, v in os.environ.items() if k != "TRIAGE_ENV_FILE"}
        env["DATABASE_URL"] = url
        say(f"migrations: downgrading to {target} with the code of {sha[:12]}")
        subprocess.run(
            [sys.executable, "-m", "app.common.migrate", "downgrade", target], cwd=tmp, env=env, check=True
        )
    finally:
        subprocess.run([*git, "worktree", "remove", "--force", str(tmp)], check=False)
        shutil.rmtree(tmp, ignore_errors=True)


async def downgrade_if_needed(ctx: ChaosContext, live_sha: str, say: Say) -> None:
    url = value(ctx.settings.chaos_database_url)
    if not url:
        say("migrations: CHAOS_DATABASE_URL unset; not checking for chaos migrations")
        return
    script = script_directory()
    current = await db_revision(url)
    if current is None or known_revision(script, current):
        return
    head = script.get_current_head()
    if head is None:
        raise ChaosError("this checkout has no migration head")
    await asyncio.to_thread(downgrade_in_worktree, live_sha, head, url, say)


async def restore_main(ctx: ChaosContext, say: Say = _print) -> bool:
    """Reset step 4: serve the last good `main` again, downgrading chaos migrations first.
    Returns whether a new deploy went live (which also restarted the service)."""
    if ctx.render is None:
        say("deploy: Render is not configured; nothing to roll back")
        return False
    main_sha = await ctx.github.branch_sha("main")
    live = await ctx.live_sha()
    if live and (main_sha.startswith(live) or live.startswith(main_sha)):
        await ctx.github.move_deploy(main_sha)
        return False
    await downgrade_if_needed(ctx, live, say)
    found = await ctx.render.find_deploy(main_sha)
    if found is not None:
        rolled = await ctx.render.rollback(found.id)
        say(f"deploy: rolling back to main {main_sha[:12]}")
        await ctx.render.wait_live(rolled.id, 900)
        await ctx.github.move_deploy(main_sha)
    else:
        say(f"deploy: main {main_sha[:12]} was never deployed; deploying it")
        await ctx.deploy_branch("main")
    return True


# ------------------------------------------------------------------ reset
async def reset(ctx: ChaosContext, *, wait: bool = True, say: Say = _print) -> list[Manifest]:
    from chaos.scenarios import SCENARIOS

    directory = ctx.settings.chaos_manifest_dir
    runs = [manifests.load(directory, r) for r in manifests.active_runs(directory)]
    scenario_ids = {m.scenario for m in runs} | {s for m in runs for s in m.details.get("compound", [])}

    # 1. every hidden switch and operational flag off
    for name in HIDDEN_FLAGS:
        await ctx.ops.switch(name, False)
    for name in OPERATIONAL_FLAGS:
        await ctx.ops.flag(name, False)
    say("switches and flags: off")

    # 2. baseline config versions (version 1 of every key)
    for key, entry in (await ctx.ops.config()).items():
        if int(entry["version"]) != 1:
            await ctx.ops.set_config(key, version=1)
            say(f"config: {key} back to version 1")

    # 4 before 3: a rollback restarts the service anyway
    restarted = await restore_main(ctx, say)
    # 3. faults that only a restart clears
    if not restarted and any(SCENARIOS[s].needs_restart for s in scenario_ids if s in SCENARIOS):
        await restart_app(ctx, say)

    # 5. chaos documents and the answer cache
    for m in runs:
        for doc_id in m.details.get("documents", []):
            await ctx.admin.delete(str(doc_id))
    if "S12" in scenario_ids:
        await ctx.admin.reindex(ctx.clock() - timedelta(hours=48))
    deleted = await ctx.ops.flush_cache()
    say(f"cache: flushed {deleted} answers")

    # 6. signals back to baseline (or 10 minutes), then settle
    if wait and runs:
        last = runs[-1]
        ok = await back_to_baseline(ctx, last.expected_signals, last.injected_at - BASELINE_LEAD)
        say("signals: back to baseline" if ok else "signals: not back to baseline after 10 minutes")
        await asyncio.sleep(SETTLE_S)

    # 7. reset_at
    now = ctx.clock()
    for m in runs:
        m.reset_at = now
        manifests.save(directory, m)
    manifests.set_active(directory, [])
    say(f"reset: done ({len(runs)} run(s))")
    return runs
