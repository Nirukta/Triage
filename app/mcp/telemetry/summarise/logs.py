# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""Log template summaries with Drain3 (spec section 8, `query_logs`).

Templates use depth 4 and similarity 0.5. Miner state and each template's first-seen time are
persisted per service in `triage.log_templates`, so `is_new_since_start` means "never seen before
the incident window" across calls and incidents. JSON log lines (the app's structlog output) are
reduced to `event` plus the event-specific keys; volatile keys (timestamps, IDs) are dropped.
"""

from __future__ import annotations

import base64
import json
import re
import zlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from drain3 import TemplateMiner  # pyright: ignore[reportMissingTypeStubs]
from drain3.memory_buffer_persistence import MemoryBufferPersistence  # pyright: ignore[reportMissingTypeStubs]
from drain3.template_miner_config import TemplateMinerConfig  # pyright: ignore[reportMissingTypeStubs]
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

TOP_TEMPLATES = 20
EXAMPLES = 3
VOLATILE_KEYS = frozenset(
    {
        "ts",
        "timestamp",
        "time",
        "level",
        "severity",
        "service",
        "logger",
        "trace_id",
        "span_id",
        "deploy_sha",
        "request_id",
        "user_id",
        "document_id",
        "conversation_id",
        "message_id",
        "incident_id",
        "job_id",
        "latency_ms",
        "duration_ms",
    }
)
LEVEL_RE = re.compile(r"\b(ERROR|CRITICAL|FATAL|WARN(?:ING)?|INFO|DEBUG)\b", re.IGNORECASE)


def _config() -> TemplateMinerConfig:
    cfg = TemplateMinerConfig()
    cfg.drain_depth = 4
    cfg.drain_sim_th = 0.5
    cfg.drain_max_clusters = 2000
    cfg.snapshot_compress_state = True
    cfg.parametrize_numeric_tokens = True
    return cfg


def parse_line(line: str) -> tuple[str, str]:
    """`(level, message_for_templating)`."""
    stripped = line.strip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            level = str(obj.get("level") or obj.get("severity") or "info").lower()  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            event = str(obj.get("event") or obj.get("msg") or obj.get("message") or "")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            extras = " ".join(
                f"{k}={obj[k]}"
                for k in sorted(obj)
                if k not in VOLATILE_KEYS and k not in {"event", "msg", "message"}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
            )
            return _norm_level(level), f"{event} {extras}".strip()
    m = LEVEL_RE.search(stripped)
    return _norm_level(m.group(1) if m else "info"), stripped


def _norm_level(level: str) -> str:
    level = level.lower()
    if level in {"error", "critical", "fatal", "exception"}:
        return "error"
    if level.startswith("warn"):
        return "warning"
    return "info"


@dataclass
class _State:
    miner: TemplateMiner
    first_seen: dict[int, str] = field(default_factory=dict)


class TemplateStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def load(self, service: str) -> _State:
        async with self._engine.connect() as conn:
            raw = await conn.scalar(
                text("SELECT state FROM triage.log_templates WHERE service = :s"), {"s": service}
            )
        handler = MemoryBufferPersistence()
        first_seen: dict[int, str] = {}
        if raw:
            packed = json.loads(zlib.decompress(bytes(raw)))
            handler.state = base64.b64decode(packed["drain"])
            first_seen = {int(k): v for k, v in packed.get("first_seen", {}).items()}
        miner = TemplateMiner(handler, _config())
        miner.persistence_handler = None  # pyright: ignore[reportAttributeAccessIssue]  # save once at the end, not on every new cluster
        return _State(miner, first_seen)

    async def save(self, service: str, state: _State) -> None:
        handler = MemoryBufferPersistence()
        state.miner.persistence_handler = handler
        state.miner.save_state("query_logs")
        state.miner.persistence_handler = None  # pyright: ignore[reportAttributeAccessIssue]
        packed = zlib.compress(
            json.dumps(
                {"drain": base64.b64encode(handler.state or b"").decode(), "first_seen": state.first_seen}
            ).encode()
        )
        async with self._engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO triage.log_templates (service, state, updated_at) VALUES (:s, :b, now()) "
                    "ON CONFLICT (service) DO UPDATE SET state = :b, updated_at = now()"
                ),
                {"s": service, "b": packed},
            )


def _iso(ts_ns: int) -> str:
    return datetime.fromtimestamp(ts_ns / 1e9, UTC).isoformat()


def learn(state: _State, lines: list[tuple[int, str, dict[str, str]]]) -> None:
    """Feed baseline lines (oldest first) so templates seen before the incident are not 'new'."""
    for ts, line, _ in sorted(lines, key=lambda x: x[0]):
        _, msg = parse_line(line)
        if not msg:
            continue
        cid = int(state.miner.add_log_message(msg)["cluster_id"])
        state.first_seen.setdefault(cid, _iso(ts))


def summarise_logs(
    state: _State, lines: list[tuple[int, str, dict[str, str]]], start: datetime
) -> dict[str, Any]:
    """`{total_lines, templates: [...top 20], level_counts}` for the incident-window lines."""
    level_counts: Counter[str] = Counter({"error": 0, "warning": 0, "info": 0})
    counts: Counter[int] = Counter()
    examples: dict[int, list[str]] = {}
    levels: dict[int, Counter[str]] = {}
    for ts, line, _ in sorted(lines, key=lambda x: x[0]):
        level, msg = parse_line(line)
        level_counts[level] += 1
        if not msg:
            continue
        cid = int(state.miner.add_log_message(msg)["cluster_id"])
        state.first_seen.setdefault(cid, _iso(ts))
        counts[cid] += 1
        levels.setdefault(cid, Counter())[level] += 1
        ex = examples.setdefault(cid, [])
        if len(ex) < EXAMPLES and line[:400] not in ex:
            ex.append(line[:400])
    clusters = {c.cluster_id: c for c in state.miner.drain.clusters}
    start_iso = start.astimezone(UTC).isoformat()

    def rank(cid: int) -> tuple[int, int, int]:
        lv = levels.get(cid, Counter())
        new = state.first_seen.get(cid, "") >= start_iso
        return (int(lv["error"] > 0) + int(new), lv["error"] + lv["warning"], counts[cid])

    top = sorted(counts, key=rank, reverse=True)[:TOP_TEMPLATES]
    templates = [
        {
            "template": clusters[cid].get_template() if cid in clusters else "",
            "count": counts[cid],
            "level": max(levels[cid], key=lambda k: levels[cid][k]) if cid in levels else "info",
            "first_seen": state.first_seen.get(cid),
            "is_new_since_start": state.first_seen.get(cid, "") >= start_iso,
            "examples": examples.get(cid, []),
        }
        for cid in top
    ]
    return {"total_lines": len(lines), "templates": templates, "level_counts": dict(level_counts)}
