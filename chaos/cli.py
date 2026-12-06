"""`python -m chaos <command>` (or `make chaos ARGS="<command>"`).

    list                                  the 16 scenarios
    inject S09 [--variant noisy] [--no-check]
    check                                 re-check the active run's expected signals now
    reset [--no-wait]                     undo every active run (spec section 11, "Reset")
    status                                active runs (IDs only)
    serve [--port 8765]                   the runner for the Triage chaos panel
    branches [--base main] [--push] [names...]   build the chaos/* git branches
    token-hash                            sha256 of QUILL_OPS_CHAOS_TOKEN, for the app's env

Every command refuses to run unless CHAOS_ALLOWED=true.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import sys
from typing import Any

from chaos import manifests
from chaos.context import ChaosContext, ChaosError
from chaos.settings import ChaosSettings, value


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="chaos", description="Inject and reset failure scenarios.")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    inj = sub.add_parser("inject")
    inj.add_argument("scenario")
    inj.add_argument("--variant", choices=["clean", "noisy", "compound"], default="clean")
    inj.add_argument("--no-check", action="store_true", help="do not wait for the expected signals")
    inj.add_argument("--noise-lead", type=float, help="seconds between distractor and injection")
    sub.add_parser("check")
    rst = sub.add_parser("reset")
    rst.add_argument("--no-wait", action="store_true", help="skip waiting for signals to settle")
    sub.add_parser("status")
    srv = sub.add_parser("serve")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8765)
    br = sub.add_parser("branches")
    br.add_argument("names", nargs="*")
    br.add_argument("--base", default="main")
    br.add_argument("--push", action="store_true")
    sub.add_parser("token-hash")
    return p


def cmd_list() -> int:
    from chaos.scenarios import COMPOUND_PAIRS, SCENARIOS

    for sid, cls in SCENARIOS.items():
        print(f"{sid}  {cls.method:<15} {cls.name}")
    print("compound pairs: " + ", ".join(f"{a}+{b}" for a, b in COMPOUND_PAIRS))
    return 0


async def cmd_async(args: argparse.Namespace, settings: ChaosSettings) -> int:
    from chaos import runner, signals
    from chaos.reset import reset

    ctx = ChaosContext.build(settings)
    try:
        if args.command == "inject":
            m = await runner.inject(
                ctx, args.scenario, args.variant, check=not args.no_check, noise_lead_s=args.noise_lead
            )
            print(f"manifest: {settings.chaos_manifest_dir / (m.run_id + '.json')}")
        elif args.command == "check":
            runs = manifests.active_runs(settings.chaos_manifest_dir)
            if not runs:
                print("no active run")
                return 1
            m = manifests.load(settings.chaos_manifest_dir, runs[-1])
            seen = await signals.check(
                ctx, m.expected_signals, m.injected_at - signals.BASELINE_LEAD, timeout_s=0
            )
            for name, ok in seen.items():
                print(f"{name}: {'seen' if ok else 'not seen'}")
        elif args.command == "reset":
            await reset(ctx, wait=not args.no_wait)
        return 0
    finally:
        await ctx.http.aclose()


def cmd_serve(args: argparse.Namespace, settings: ChaosSettings) -> int:
    import uvicorn

    from chaos.server import make_app

    token = value(settings.chaos_runner_token)
    if not token or len(token) < 32:
        print("CHAOS_RUNNER_TOKEN must be set (at least 32 characters) to serve", file=sys.stderr)
        return 2
    uvicorn.run(make_app(ChaosContext.build(settings), token), host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    settings = ChaosSettings()
    if not settings.chaos_allowed:
        print("refusing to run: set CHAOS_ALLOWED=true (never on Render)", file=sys.stderr)
        return 2
    try:
        return run(args, settings)
    except (ChaosError, KeyError, ValueError) as exc:
        print(f"chaos: {exc}", file=sys.stderr)
        return 1


def run(args: argparse.Namespace, settings: ChaosSettings) -> int:
    command: Any = args.command
    if command == "list":
        return cmd_list()
    if command == "status":
        runs = manifests.active_runs(settings.chaos_manifest_dir)
        print("active: " + (", ".join(runs) if runs else "none"))
        return 0
    if command == "token-hash":
        token = value(settings.quill_ops_chaos_token)
        if not token:
            print("QUILL_OPS_CHAOS_TOKEN is not set", file=sys.stderr)
            return 2
        print(hashlib.sha256(token.encode()).hexdigest())
        return 0
    if command == "branches":
        from chaos.branches import BRANCHES, build

        build(args.base, args.names or list(BRANCHES), args.push, print)
        return 0
    if command == "serve":
        return cmd_serve(args, settings)
    return asyncio.run(cmd_async(args, settings))
