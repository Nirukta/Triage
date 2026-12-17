"""Specialist runner (spec section 9, "Specialist runner").

1. Messages: system prompt, task JSON, prior findings summary (≤ 1,500 tokens).
2. Only that specialist's MCP tools are bound.
3. Loop: model call → tool calls (parallel, max 3 per turn) → each result wrapped as
   `<tool_result source="..." evidence_id="...">...</tool_result>` → repeat.
4. Stop on the final report, or after `max_tool_calls` / 20 s per tool / 4 min wall clock; on a
   limit, force a final "report what you have" call.
5. Evidence IDs the report cites that no tool returned are dropped with a warning step.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel

from app.common.logging import get_logger
from app.quill.rag.chunking import count_tokens
from app.triage.agents.budget import MAX_TOOL_CALLS_PER_TURN, SPECIALIST_WALL_S, TOOL_TIMEOUT_S
from app.triage.agents.llm import AgentLLM, few_shot_messages, system_message
from app.triage.agents.prompts import Prompt
from app.triage.agents.reports import read_report
from app.triage.agents.state import Evidence, EvidenceReport, Task
from app.triage.events import Agent, StepEmitter

log = get_logger(__name__)

PRIOR_MAX_TOKENS = 1500
RESULT_MAX_CHARS = 6000
STEP_SUMMARY_MAX_CHARS = 2000
KNOWN_SOURCES = {
    "metrics",
    "logs",
    "traces",
    "llm",
    "git",
    "config",
    "flags",
    "migrations",
    "containers",
    "runbook",
    "past_incident",
    "anomaly",
}


class ToolLike(Protocol):
    name: str

    async def ainvoke(self, input: Any) -> Any: ...


@dataclass
class LoopResult:
    content: str
    evidence: dict[str, Evidence] = field(default_factory=lambda: dict[str, Evidence]())
    tool_calls: int = 0
    limit_hit: str | None = None


def tool_specs(tools: Sequence[Any]) -> list[dict[str, Any]]:
    return [convert_to_openai_tool(t) for t in tools]


def content_text(raw: Any) -> str:
    """LangChain/MCP tool output (str, content blocks or (content, artifact)) → text."""
    if isinstance(raw, tuple):
        raw = raw[0]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts: list[str] = []
        for block in raw:  # pyright: ignore[reportUnknownVariableType]
            if isinstance(block, dict):
                parts.append(str(block.get("text", "")))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            else:
                parts.append(str(block))  # pyright: ignore[reportUnknownArgumentType]
        return "".join(parts)
    return str(cast(object, raw))


def parse_tool_result(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {"evidence_id": None, "source": "unknown", "summary": text[:RESULT_MAX_CHARS], "error": None}
    return value if isinstance(value, dict) else {"evidence_id": None, "source": "unknown", "summary": value}  # pyright: ignore[reportUnknownVariableType]


def wrap(result: dict[str, Any]) -> str:
    body = {k: result.get(k) for k in ("summary", "truncated", "notes", "error")}
    text = json.dumps(body, default=str)
    if len(text) > RESULT_MAX_CHARS:
        text = text[:RESULT_MAX_CHARS] + ' ..."(cut)"'
    return f'<tool_result source="{result.get("source", "unknown")}" evidence_id="{result.get("evidence_id") or "none"}">{text}</tool_result>'


def prior_summary(evidence: Mapping[str, Evidence], hypotheses_text: str) -> str:
    """Prior findings, newest first, cut to ~1,500 tokens."""
    lines = [hypotheses_text] if hypotheses_text else []
    for ev in reversed(list(evidence.values())):
        lines.append(f"- [{ev.id}] ({ev.source}/{ev.tool}) {ev.finding}")
    out: list[str] = []
    used = 0
    for line in lines:
        n = count_tokens(line)
        if used + n > PRIOR_MAX_TOKENS:
            out.append("- (older findings omitted)")
            break
        out.append(line)
        used += n
    return "\n".join(out)


def _finding_from(result: dict[str, Any]) -> str:
    if result.get("error"):
        return f"error: {result['error']}"
    return json.dumps(result.get("summary"), default=str)[:300]


class ToolLoop:
    """The model ↔ tools loop shared by the specialists, verify and the single agent."""

    def __init__(
        self,
        llm: AgentLLM,
        emitter: StepEmitter | None,
        incident_id: str,
        agent: Agent,
        tools: Sequence[ToolLike],
    ) -> None:
        self.llm = llm
        self.emitter = emitter
        self.incident_id = incident_id
        self.agent: Agent = agent
        self.tools = {t.name: t for t in tools}
        self.specs = tool_specs(list(tools))

    async def _emit(self, step_type: Any, content: dict[str, Any], **kw: Any) -> None:
        if self.emitter is not None:
            await self.emitter.emit(self.incident_id, self.agent, step_type, content, **kw)

    async def _invoke(self, call: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
        name = str(call.function.name)
        args: dict[str, Any]
        try:
            args = dict(json.loads(call.function.arguments or "{}"))
        except (ValueError, TypeError):
            args = {}
        await self._emit("tool_call", {"tool": name, "args": args})
        started = time.perf_counter()
        tool = self.tools.get(name)
        if tool is None:
            result: dict[str, Any] = {
                "evidence_id": None,
                "source": "unknown",
                "error": {
                    "code": "bad_query",
                    "hint": f"no tool named {name!r}; use one of {sorted(self.tools)}",
                },
            }
        else:
            try:
                raw = await asyncio.wait_for(tool.ainvoke(args), TOOL_TIMEOUT_S)
                result = parse_tool_result(content_text(raw))
            except TimeoutError:
                result = {
                    "evidence_id": None,
                    "source": "unknown",
                    "error": {"code": "query_timeout", "hint": "tool took too long"},
                }
            except Exception as exc:
                log.warning("tool_invoke_failed", tool=name, error_type=type(exc).__name__)
                result = {
                    "evidence_id": None,
                    "source": "unknown",
                    "error": {"code": "bad_query", "hint": str(exc)[:300]},
                }
        summary_text = json.dumps(result.get("summary"), default=str)[:STEP_SUMMARY_MAX_CHARS]
        await self._emit(
            "tool_result",
            {
                "tool": name,
                "evidence_id": result.get("evidence_id"),
                "error": result.get("error"),
                "summary": summary_text,
            },
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return name, args, result

    async def run(
        self,
        prompt: Prompt,
        user: str,
        output_model: type[BaseModel],
        *,
        max_tool_calls: int,
        wall_s: float = SPECIALIST_WALL_S,
        role: str,
    ) -> LoopResult:
        messages: list[dict[str, Any]] = [
            system_message(prompt, output_model),
            *few_shot_messages(prompt),
            {"role": "user", "content": user},
        ]
        out = LoopResult(content="")
        deadline = time.monotonic() + wall_s
        while True:
            if out.tool_calls >= max_tool_calls:
                out.limit_hit = "tool_calls"
                break
            if time.monotonic() >= deadline:
                out.limit_hit = "wall_clock"
                break
            if self.llm.tracker.exhausted():
                out.limit_hit = "budget"
                break
            result = await self.llm.call(prompt, messages, role=role, tools=self.specs)
            message = result.raw.choices[0].message if result.raw is not None and result.raw.choices else None
            calls = list(getattr(message, "tool_calls", None) or [])
            if message is not None and message.content and calls:
                await self._emit(
                    "thought", {"text": message.content[:500]}, tokens=result.tokens_in + result.tokens_out
                )
            if not calls:
                out.content = result.content
                return out
            room = max_tool_calls - out.tool_calls
            run_now = calls[: min(MAX_TOOL_CALLS_PER_TURN, room)]
            messages.append(
                {
                    "role": "assistant",
                    "content": message.content if message is not None else "",
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.function.name, "arguments": c.function.arguments},
                        }
                        for c in calls
                    ],
                }
            )
            results = await asyncio.gather(*[self._invoke(c) for c in run_now])
            for call, (name, args, res) in zip(run_now, results, strict=True):
                eid = res.get("evidence_id")
                if eid:
                    source = str(res.get("source") or "unknown")
                    out.evidence[str(eid)] = Evidence(
                        id=str(eid),
                        source=source if source in KNOWN_SOURCES else "metrics",  # type: ignore[arg-type]
                        tool=name,
                        query=json.dumps(args, default=str)[:500],
                        finding=_finding_from(res),
                    )
                messages.append({"role": "tool", "tool_call_id": call.id, "content": wrap(res)})
            for call in calls[len(run_now) :]:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": '{"error": "skipped: at most 3 tool calls per turn"}',
                    }
                )
            out.tool_calls += len(run_now)
        # A limit was hit: force the final report without tools.
        messages.append(
            {
                "role": "user",
                "content": f"Limit reached ({out.limit_hit}). Stop calling tools and report what you have now, "
                "as the JSON object described in the output format.",
            }
        )
        result = await self.llm.call(prompt, messages, role=role, json_mode=True)
        out.content = result.content
        return out


async def run_specialist(
    llm: AgentLLM,
    emitter: StepEmitter | None,
    incident_id: str,
    prompt: Prompt,
    task: Task,
    tools: Sequence[ToolLike],
    prior: str,
    known_evidence: Mapping[str, Evidence],
    *,
    alerts: str = "(none)",
) -> tuple[EvidenceReport, dict[str, Evidence], int]:
    """Run one specialist task; returns the validated report, the new evidence and calls used."""
    agent: Agent = task.agent
    user = f"Incident: {incident_id}\nAlerts:\n{alerts}\nTask: {task.model_dump_json()}\n\nPrior findings and hypotheses:\n{prior or '(none yet)'}"
    loop = ToolLoop(llm, emitter, incident_id, agent, tools)
    res = await loop.run(prompt, user, EvidenceReport, max_tool_calls=task.max_tool_calls, role=task.agent)
    report, left_out = await _parse_report(llm, prompt, res.content, incident_id, agent)
    if left_out:
        log.warning("report_items_left_out", agent=agent, count=left_out)
        if emitter is not None:
            await emitter.emit(
                incident_id,
                agent,
                "message",
                {"level": "warning", "text": "left out unreadable report items", "count": left_out},
            )
    report, dropped = clean_report(report, res.evidence, known_evidence)
    report.tool_calls_used = res.tool_calls
    if dropped and emitter is not None:
        await emitter.emit(
            incident_id,
            agent,
            "message",
            {"level": "warning", "text": "dropped unknown evidence IDs", "ids": dropped},
        )
    return report, res.evidence, res.tool_calls


async def _parse_report(
    llm: AgentLLM, prompt: Prompt, content: str, incident_id: str, agent: Agent
) -> tuple[EvidenceReport, int]:
    """The report and how many unreadable items it lost; the model is asked again only when the
    reply holds nothing usable."""
    try:
        return read_report(content, agent)
    except ValueError as exc:
        left_out = 0

        def parse(text: str) -> EvidenceReport:
            nonlocal left_out
            report, left_out = read_report(text, agent)
            return report

        fixed = await llm.structured(
            prompt,
            f"Your final report did not validate: {str(exc)[:1000]}\nYour reply was:\n{content[:4000]}\n"
            "Reply with only the corrected JSON report.",
            EvidenceReport,
            role=f"{agent}_report",
            incident_id=incident_id,
            agent=agent,
            parse=parse,
        )
        return fixed or EvidenceReport(agent=agent), left_out  # type: ignore[arg-type]


def clean_report(
    report: EvidenceReport, new: Mapping[str, Evidence], known: Mapping[str, Evidence]
) -> tuple[EvidenceReport, list[str]]:
    """Keep only evidence IDs some tool returned; findings take source/tool/query from the tool."""
    valid = {**known, **new}
    dropped: list[str] = []
    findings: list[Evidence] = []
    for f in report.findings:
        base = valid.get(f.id)
        if base is None:
            dropped.append(f.id)
            continue
        findings.append(base.model_copy(update={"finding": f.finding[:500] or base.finding}))
    for v in report.verdicts:
        keep = [e for e in v.evidence_ids if e in valid]
        dropped.extend(e for e in v.evidence_ids if e not in valid)
        v.evidence_ids = keep
    for h in report.new_hypotheses:
        keep = [e for e in h.evidence_ids if e in valid]
        dropped.extend(e for e in h.evidence_ids if e not in valid)
        h.evidence_ids = keep
        h.status = "open"
    report.findings = findings
    return report, sorted(set(dropped))
