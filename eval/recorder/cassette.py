"""Cassettes: recorded tool calls, replayed instead of the MCP servers (spec section 14).

- Key: tool name + arguments normalised: datetimes become offsets in seconds from the manifest's
  `injected_at`, rounded to 60 s; strings are stripped; dict keys sorted.
- Stored as `eval/cassettes/<scenario>/<variant>/<run_id>.jsonl`: a `meta` line, then one line
  per call (key, tool, normalised args, result, unsummarised result).
- Lookup: exact key, else the nearest call with the same tool and the same non-time arguments
  within +/-300 s; else `{"error": {"code": "no_data"}}`, counted as a replay miss.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

ROUND_S = 60
NEAR_S = 300
CASSETTES = Path(__file__).resolve().parents[1] / "cassettes"
MISS = {"evidence_id": None, "source": "unknown", "summary": None, "error": {"code": "no_data"}}


def parse_time(value: str) -> datetime | None:
    if len(value) < 16 or value[4] != "-" or value[10] not in "T ":
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def normalise(value: Any, ref: datetime) -> Any:
    if isinstance(value, dict):
        return {str(k): normalise(v, ref) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType, reportUnknownLambdaType]
    if isinstance(value, list | tuple):
        return [normalise(v, ref) for v in value]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, datetime):
        return {"$t": _offset(value, ref)}
    if isinstance(value, str):
        stripped = value.strip()
        when = parse_time(stripped)
        return {"$t": _offset(when, ref)} if when else stripped
    return value


def _offset(when: datetime, ref: datetime) -> int:
    if when.tzinfo is None and ref.tzinfo is not None:
        when = when.replace(tzinfo=ref.tzinfo)
    return round((when - ref).total_seconds() / ROUND_S) * ROUND_S


def split_times(norm: Any) -> tuple[Any, list[int]]:
    """(the arguments with every time replaced by a marker, the time offsets in order)."""
    times: list[int] = []

    def walk(v: Any) -> Any:
        if isinstance(v, dict):
            if set(v) == {"$t"}:  # pyright: ignore[reportUnknownArgumentType]
                times.append(int(v["$t"]))  # pyright: ignore[reportUnknownArgumentType]
                return "$t"
            return {k: walk(x) for k, x in v.items()}  # pyright: ignore[reportUnknownVariableType]
        if isinstance(v, list):
            return [walk(x) for x in v]  # pyright: ignore[reportUnknownVariableType]
        return v

    return walk(norm), times


def call_key(tool: str, norm_args: Any) -> str:
    return json.dumps([tool, norm_args], sort_keys=True, default=str)


@dataclass
class Call:
    tool: str
    args: Any  # normalised
    result: str
    raw_result: str | None = None

    @property
    def key(self) -> str:
        return call_key(self.tool, self.args)


@dataclass
class Cassette:
    meta: dict[str, Any]
    calls: list[Call] = field(default_factory=lambda: list[Call]())
    misses: int = 0

    # ---------------------------------------------------------------- build and store
    @classmethod
    def from_recordings(
        cls, meta: dict[str, Any], rows: list[dict[str, Any]], injected_at: datetime
    ) -> Cassette:
        calls = [
            Call(str(r["tool"]), normalise(r["args"], injected_at), str(r["result"]), r.get("raw_result"))
            for r in rows
        ]
        return cls(meta, calls)

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps({"meta": self.meta}, default=str)]
        lines += [
            json.dumps(
                {
                    "key": c.key,
                    "tool": c.tool,
                    "args": c.args,
                    "result": c.result,
                    "raw_result": c.raw_result,
                },
                default=str,
            )
            for c in self.calls
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> Cassette:
        meta: dict[str, Any] = {}
        calls: list[Call] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if "meta" in row:
                meta = dict(row["meta"])
            else:
                calls.append(Call(str(row["tool"]), row["args"], str(row["result"]), row.get("raw_result")))
        return cls(meta, calls)

    # ---------------------------------------------------------------- replay
    def lookup(
        self, tool: str, args: dict[str, Any], ref: datetime, *, raw: bool = False
    ) -> tuple[str, bool]:
        """(result text, hit). `ref` is the replay's own `injected_at`."""
        norm = normalise(args, ref)
        key = call_key(tool, norm)
        for c in self.calls:
            if c.key == key:
                return self._text(c, raw), True
        shape, times = split_times(norm)
        best: tuple[int, Call] | None = None
        for c in self.calls:
            if c.tool != tool:
                continue
            c_shape, c_times = split_times(c.args)
            if c_shape != shape or len(c_times) != len(times):
                continue
            distance = max((abs(a - b) for a, b in zip(times, c_times, strict=True)), default=0)
            if distance <= NEAR_S and (best is None or distance < best[0]):
                best = (distance, c)
        if best is not None:
            return self._text(best[1], raw), True
        self.misses += 1
        return json.dumps(MISS), False

    @staticmethod
    def _text(call: Call, raw: bool) -> str:
        return call.raw_result if raw and call.raw_result is not None else call.result


def cassette_path(scenario: str, variant: str, run_id: str, root: Path = CASSETTES) -> Path:
    return root / scenario / variant / f"{run_id}.jsonl"
