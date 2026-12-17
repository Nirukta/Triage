"""quill-ops: config, flags, hidden chaos switches, ops events and boot records (spec section 7).

Every module reads config and flags through `OpsStore`'s in-process cache (refreshed from
Postgres, TTL 30 s), so changes apply without restarts. Writes invalidate the local cache at once.
Token checks live in `app/quill_ops/routes.py` and `app/quill_ops/interface.py`; this class
assumes the caller is already authorised.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.common.errors import BadRequest, NotFound
from app.common.grafana import Annotator
from app.common.ids import new_id
from app.common.logging import get_logger
from app.quill_ops.baseline import BASELINE_CONFIG, CONFIG_KEYS, HIDDEN_FLAGS, OPERATIONAL_FLAGS
from app.quill_ops.boot import ENV_PREFIX, diff_settings, start_reason

log = get_logger(__name__)

CACHE_TTL_S = 30.0
SYSTEM_ACTOR = "system"


@dataclass(frozen=True)
class Flag:
    name: str
    enabled: bool
    params: dict[str, Any]
    hidden: bool


@dataclass
class _Snapshot:
    config: dict[str, tuple[int, Any]] = field(default_factory=dict)  # key -> (version, value)
    flags: dict[str, Flag] = field(default_factory=dict)
    loaded_at: float = 0.0


def _json(value: Any) -> str:
    return json.dumps(value)


def _load(value: Any) -> Any:
    """JSONB values arrive already decoded (SQLAlchemy registers asyncpg's JSON codecs)."""
    return value


def preview(value: Any, limit: int = 160) -> str:
    raw = value if isinstance(value, str) else json.dumps(value)
    return raw if len(raw) <= limit else raw[: limit - 1] + "…"


class OpsStore:
    def __init__(self, engine: AsyncEngine, annotator: Annotator | None = None, ttl_s: float = CACHE_TTL_S):
        self._engine = engine
        self._annotator = annotator or Annotator()
        self._ttl_s = ttl_s
        self._snapshot = _Snapshot()
        self._boot_id: str | None = None

    # ------------------------------------------------------------ cache
    async def refresh(self) -> None:
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(text("SELECT key, version, value FROM quill.config WHERE is_active"))
            ).all()
            flag_rows = (
                await conn.execute(text("SELECT name, enabled, params, hidden FROM quill.ops_flags"))
            ).all()
        snap = _Snapshot(loaded_at=time.monotonic())
        for key, version, value in rows:
            snap.config[str(key)] = (int(version), _load(value))
        for name, enabled, params, hidden in flag_rows:
            snap.flags[str(name)] = Flag(str(name), bool(enabled), dict(_load(params) or {}), bool(hidden))
        self._snapshot = snap

    async def _fresh(self) -> _Snapshot:
        if time.monotonic() - self._snapshot.loaded_at > self._ttl_s:
            try:
                await self.refresh()
            except Exception as exc:  # keep serving the last good snapshot
                log.warning("ops_refresh_failed", error_type=type(exc).__name__)
                if not self._snapshot.config:
                    self._snapshot = _Snapshot(
                        config={k: (1, v) for k, v in BASELINE_CONFIG.items()}, loaded_at=time.monotonic()
                    )
        return self._snapshot

    def invalidate(self) -> None:
        self._snapshot.loaded_at = 0.0

    async def config(self, key: str) -> Any:
        snap = await self._fresh()
        if key in snap.config:
            return snap.config[key][1]
        return BASELINE_CONFIG[key]

    async def config_version(self, key: str) -> int:
        snap = await self._fresh()
        return snap.config[key][0] if key in snap.config else 1

    async def flag(self, name: str) -> Flag:
        snap = await self._fresh()
        return snap.flags.get(name) or Flag(name, False, {}, name in HIDDEN_FLAGS)

    async def enabled(self, name: str) -> bool:
        return (await self.flag(name)).enabled

    def peek(self, name: str) -> bool:
        """Cached flag state without touching the database (for synchronous hooks)."""
        flag = self._snapshot.flags.get(name)
        return bool(flag and flag.enabled)

    # ------------------------------------------------------------ seeding
    async def seed_baseline(self) -> None:
        """Insert baseline config (version 1, active) and every flag (off) if missing."""
        async with self._engine.begin() as conn:
            for key, value in BASELINE_CONFIG.items():
                await conn.execute(
                    text(
                        "INSERT INTO quill.config (key, value, version, is_active, updated_by) "
                        "SELECT :key, CAST(:value AS JSONB), 1, true, :actor "
                        "WHERE NOT EXISTS (SELECT 1 FROM quill.config WHERE key = :key)"
                    ),
                    {"key": key, "value": _json(value), "actor": SYSTEM_ACTOR},
                )
            for name in (*OPERATIONAL_FLAGS, *HIDDEN_FLAGS):
                await conn.execute(
                    text(
                        "INSERT INTO quill.ops_flags (name, enabled, params, hidden, updated_by) "
                        "VALUES (:name, false, '{}', :hidden, :actor) ON CONFLICT (name) DO NOTHING"
                    ),
                    {"name": name, "hidden": name in HIDDEN_FLAGS, "actor": SYSTEM_ACTOR},
                )
        self.invalidate()

    # ------------------------------------------------------------ writes
    async def _event(
        self,
        conn: AsyncConnection,
        kind: str,
        subject: str,
        old: Any,
        new: Any,
        actor: str,
        hidden: bool = False,
        at: datetime | None = None,
    ) -> None:
        await conn.execute(
            text(
                "INSERT INTO quill.ops_events (id, kind, subject, old_value, new_value, actor, hidden, at) "
                "VALUES (:id, :kind, :subject, CAST(:old AS JSONB), CAST(:new AS JSONB), :actor, :hidden, "
                "COALESCE(:at, now()))"
            ),
            {
                "id": new_id(),
                "kind": kind,
                "subject": subject,
                "old": None if old is None else _json(old),
                "new": None if new is None else _json(new),
                "actor": actor,
                "hidden": hidden,
                "at": at,
            },
        )

    async def set_config(
        self, key: str, *, actor: str, version: int | None = None, value: Any = None
    ) -> dict[str, Any]:
        """Activate an existing version, or store `value` as a new version and activate it."""
        if key not in CONFIG_KEYS:
            raise BadRequest(f"Unknown config key {key!r}", {"key": key})
        if version is None and value is None:
            raise BadRequest("Give a version to activate or a value to store")
        async with self._engine.begin() as conn:
            await conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})
            current = (
                await conn.execute(
                    text("SELECT version, value FROM quill.config WHERE key = :key AND is_active"),
                    {"key": key},
                )
            ).first()
            existing = None
            if version is not None:
                existing = (
                    await conn.execute(
                        text("SELECT value FROM quill.config WHERE key = :key AND version = :v"),
                        {"key": key, "v": version},
                    )
                ).first()
            if value is None and existing is None:
                raise NotFound(f"{key} has no version {version}", {"key": key, "version": version})
            if value is not None and existing is None:
                if version is None:
                    top = await conn.scalar(
                        text("SELECT max(version) FROM quill.config WHERE key = :key"), {"key": key}
                    )
                    version = int(top or 0) + 1
                await conn.execute(
                    text(
                        "INSERT INTO quill.config (key, value, version, is_active, updated_by) "
                        "VALUES (:key, CAST(:value AS JSONB), :v, false, :actor)"
                    ),
                    {"key": key, "value": _json(value), "v": version, "actor": actor},
                )
                new_value = value
            else:
                new_value = _load(existing[0]) if existing is not None else value
            if version is None:  # unreachable: set above in every branch
                raise BadRequest("No version to activate")
            await conn.execute(
                text("UPDATE quill.config SET is_active = false WHERE key = :key"), {"key": key}
            )
            await conn.execute(
                text(
                    "UPDATE quill.config SET is_active = true, updated_by = :actor, updated_at = now() "
                    "WHERE key = :key AND version = :v"
                ),
                {"key": key, "v": version, "actor": actor},
            )
            old_version = int(current[0]) if current else None
            await self._event(
                conn,
                "config",
                key,
                {"version": old_version, "value": _load(current[1]) if current else None},
                {"version": version, "value": new_value},
                actor,
            )
        self.invalidate()
        log.info("config_changed", key=key, old_version=old_version, new_version=version, actor=actor)
        await self._annotator.annotate(f"config {key} v{old_version}→v{version}", ["config"])
        return {"key": key, "version": version, "previous_version": old_version}

    async def set_flag(
        self, name: str, *, enabled: bool, actor: str, params: dict[str, Any] | None = None, hidden: bool
    ) -> Flag:
        """`hidden=False` sets an operational flag; `hidden=True` a chaos switch."""
        allowed = HIDDEN_FLAGS if hidden else OPERATIONAL_FLAGS
        if name not in allowed:
            raise NotFound(f"Unknown flag {name!r}", {"name": name})
        async with self._engine.begin() as conn:
            old = (
                await conn.execute(
                    text("SELECT enabled, params FROM quill.ops_flags WHERE name = :n"), {"n": name}
                )
            ).first()
            await conn.execute(
                text(
                    "INSERT INTO quill.ops_flags (name, enabled, params, hidden, updated_by, updated_at) "
                    "VALUES (:n, :e, CAST(:p AS JSONB), :h, :a, now()) "
                    "ON CONFLICT (name) DO UPDATE SET enabled = :e, params = CAST(:p AS JSONB), "
                    "updated_by = :a, updated_at = now()"
                ),
                {"n": name, "e": enabled, "p": _json(params or {}), "h": hidden, "a": actor},
            )
            await self._event(
                conn,
                "flag",
                name,
                {"enabled": bool(old[0]) if old else False},
                {"enabled": enabled, "params": params or {}},
                actor,
                hidden=hidden,
            )
        self.invalidate()
        if not hidden:  # chaos switches leave no visible trace
            log.info("flag_changed", name=name, enabled=enabled, actor=actor)
            await self._annotator.annotate(f"flag {name} {'on' if enabled else 'off'}", ["flag"])
        return Flag(name, enabled, params or {}, hidden)

    async def record_event(self, kind: str, subject: str, new: Any, actor: str, old: Any = None) -> None:
        async with self._engine.begin() as conn:
            await self._event(conn, kind, subject, old, new, actor)

    # ------------------------------------------------------------ reads (never hidden rows)
    async def active_config(self) -> dict[str, dict[str, Any]]:
        snap = await self._fresh()
        return {k: {"version": v, "value": val} for k, (v, val) in sorted(snap.config.items())}

    async def config_history(self, since: datetime | None) -> list[dict[str, Any]]:
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT key, version, value, is_active, updated_by, updated_at FROM quill.config "
                        "WHERE (CAST(:since AS TIMESTAMPTZ) IS NULL OR updated_at >= :since) ORDER BY key, version"
                    ),
                    {"since": since},
                )
            ).all()
        return [
            {
                "key": r[0],
                "version": int(r[1]),
                "value": _load(r[2]),
                "is_active": bool(r[3]),
                "actor": r[4],
                "at": r[5].isoformat(),
            }
            for r in rows
        ]

    async def events(self, since: datetime | None, kind: str | None = None) -> list[dict[str, Any]]:
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, kind, subject, old_value, new_value, actor, at FROM quill.ops_events "
                        "WHERE NOT hidden AND (CAST(:since AS TIMESTAMPTZ) IS NULL OR at >= :since) "
                        "AND (CAST(:kind AS TEXT) IS NULL OR kind = :kind) ORDER BY at"
                    ),
                    {"since": since, "kind": kind},
                )
            ).all()
        return [
            {
                "id": r[0],
                "kind": r[1],
                "subject": r[2],
                "old_value": _load(r[3]),
                "new_value": _load(r[4]),
                "actor": r[5],
                "at": r[6].isoformat(),
            }
            for r in rows
        ]

    async def visible_flags(self) -> list[dict[str, Any]]:
        snap = await self._fresh()
        return [
            {"name": f.name, "enabled": f.enabled, "params": f.params}
            for f in sorted(snap.flags.values(), key=lambda f: f.name)
            if not f.hidden
        ]

    async def deploys(self, since: datetime | None) -> list[dict[str, Any]]:
        events = await self.events(since, "deploy")
        return [
            {
                "sha": e["subject"],
                "at": e["at"],
                "actor": e["actor"],
                "workflow_run_url": (e["new_value"] or {}).get("workflow_run_url"),
                "previous_sha": (e["new_value"] or {}).get("previous_sha"),
                "alembic_head": (e["new_value"] or {}).get("alembic_head"),
            }
            for e in events
        ]

    async def flush_answer_cache(self, namespace: str, actor: str) -> int:
        if namespace != "answers":
            raise BadRequest("Only the 'answers' namespace exists", {"namespace": namespace})
        async with self._engine.begin() as conn:
            result = await conn.execute(text("DELETE FROM quill.answer_cache"))
            await self._event(conn, "cache_flush", namespace, None, {"deleted": result.rowcount}, actor)  # type: ignore[attr-defined]
        return int(result.rowcount)  # type: ignore[attr-defined]

    # ------------------------------------------------------------ boot records
    async def record_boot(
        self,
        deploy_sha: str,
        alembic_head: str | None,
        actor: str = "render",
        *,
        settings: dict[str, str] | None = None,
        instance: str | None = None,
    ) -> dict[str, Any]:
        """Write the boot record with the reason for the start; also a deploy record when the SHA
        changed since the last boot, and a config record for each host setting that changed."""
        boot_id = new_id()
        async with self._engine.begin() as conn:
            before = _load(
                await conn.scalar(
                    text(
                        "SELECT new_value FROM quill.ops_events WHERE kind = 'service' "
                        "AND new_value->>'action' = 'start' ORDER BY at DESC LIMIT 1"
                    )
                )
            )
            previous = before.get("deploy_sha") if before else None
            stopped = bool(
                before
                and before.get("boot_id")
                and await conn.scalar(
                    text(
                        "SELECT true FROM quill.ops_events WHERE kind = 'service' "
                        "AND new_value->>'action' = 'stop' AND new_value->>'boot_id' = :boot LIMIT 1"
                    ),
                    {"boot": before["boot_id"]},
                )
            )
            old_settings = before.get("settings") if before else None
            changes = [] if settings is None else diff_settings(old_settings, settings)
            record = {
                "action": "start",
                "boot_id": boot_id,
                "instance": instance,
                "deploy_sha": deploy_sha,
                "previous_sha": previous,
                "alembic_head": alembic_head,
                "reason": start_reason(
                    before,
                    deploy_sha=deploy_sha,
                    instance=instance,
                    changes=changes,
                    previous_stopped=stopped,
                ),
                "settings": settings,
            }
            await self._event(conn, "service", "start", None, record, actor)
            for c in changes:
                await self._event(
                    conn, "config", f"{ENV_PREFIX}{c.name}", {"value": c.old}, {"value": c.new}, actor
                )
            if previous != deploy_sha:
                await self._event(
                    conn,
                    "deploy",
                    deploy_sha,
                    {"sha": previous},
                    {
                        "sha": deploy_sha,
                        "previous_sha": previous,
                        "alembic_head": alembic_head,
                        "workflow_run_url": None,
                    },
                    actor,
                )
        self._boot_id = boot_id
        if previous != deploy_sha:
            await self._annotator.annotate(f"deploy {deploy_sha[:12]}", ["deploy"])
        if changes:
            names = ", ".join(c.name for c in changes)
            await self._annotator.annotate(f"settings changed on the host: {names}", ["config"])
        return record

    async def record_service_event(self, action: str, deploy_sha: str, reason: str | None = None) -> None:
        await self.record_event(
            "service",
            action,
            {"action": action, "deploy_sha": deploy_sha, "reason": reason, "boot_id": self._boot_id},
            SYSTEM_ACTOR,
        )
