"""A scripted LLM and fake tools for agent tests (no network, no database)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from app.common.llm import ChatResult
from app.triage.agents.budget import Budgets, BudgetTracker
from app.triage.agents.llm import AgentLLM

Reply = str | dict[str, Any] | list[tuple[str, dict[str, Any]]]


def _message(reply: Reply) -> tuple[str, Any]:
    if isinstance(reply, list):  # tool calls
        calls = [
            SimpleNamespace(id=f"call_{i}", function=SimpleNamespace(name=name, arguments=json.dumps(args)))
            for i, (name, args) in enumerate(reply)
        ]
        msg = SimpleNamespace(content="checking", tool_calls=calls)
        return "checking", msg
    content = reply if isinstance(reply, str) else json.dumps(reply)
    return content, SimpleNamespace(content=content, tool_calls=None)


@dataclass
class ScriptedLLM:
    """Pops replies in order; a callable reply gets the messages and returns a Reply."""

    replies: list[Reply | Callable[[Sequence[Mapping[str, Any]]], Reply]]
    calls: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())
    tokens_per_call: int = 100

    async def chat(self, alias: str, messages: Sequence[Mapping[str, Any]], **kw: Any) -> ChatResult:
        self.calls.append({"alias": alias, "messages": list(messages), **kw})
        if not self.replies:
            raise AssertionError("ScriptedLLM ran out of replies")
        nxt = self.replies.pop(0)
        reply = nxt(messages) if callable(nxt) else nxt
        content, msg = _message(reply)
        raw = SimpleNamespace(choices=[SimpleNamespace(message=msg)])
        return ChatResult(
            content, alias, "m", self.tokens_per_call // 2, self.tokens_per_call // 2, 0.0, 1, 1, raw
        )


def agent_llm(script: ScriptedLLM, budgets: Budgets | None = None) -> AgentLLM:
    tracker = BudgetTracker("inc1", None, budgets or Budgets())
    return AgentLLM(script, tracker, None)  # type: ignore[arg-type]


def fake_tool(
    name: str, source: str = "metrics", summary: dict[str, Any] | None = None
) -> tuple[Any, list[dict[str, Any]]]:
    """A LangChain tool returning ToolResult JSON like the MCP tools; also returns its call log."""
    from langchain_core.tools import StructuredTool

    calls: list[dict[str, Any]] = []

    async def run(**kwargs: Any) -> str:
        calls.append(kwargs)
        return json.dumps(
            {
                "evidence_id": f"ev_{name}_{len(calls)}",
                "source": source,
                "summary": summary or {},
                "truncated": False,
                "notes": [],
                "error": None,
            }
        )

    schema = {
        "type": "object",
        "properties": {"service": {"type": "string"}, "i": {"type": "integer"}},
        "required": [],
    }
    tool = StructuredTool.from_function(
        coroutine=run, name=name, description=f"fake {name}", args_schema=schema
    )
    return tool, calls


@dataclass
class RoleScriptedLLM:
    """Replies per prompt name (taken from `prompt_version`), so parallel specialists are deterministic."""

    replies: dict[str, list[Reply]]
    calls: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())
    fail_on: str | None = None

    async def chat(self, alias: str, messages: Sequence[Mapping[str, Any]], **kw: Any) -> ChatResult:
        name = str(kw.get("prompt_version") or "").split("@")[0]
        self.calls.append({"name": name, "alias": alias, "messages": list(messages), **kw})
        if self.fail_on == name:
            raise RuntimeError(f"simulated worker crash in {name}")
        queue = self.replies.get(name)
        if not queue:
            raise AssertionError(f"no scripted reply left for {name}")
        content, msg = _message(queue.pop(0))
        raw = SimpleNamespace(choices=[SimpleNamespace(message=msg)])
        return ChatResult(content, alias, "m", 60, 40, 0.001, 1, 1, raw)


@dataclass
class FakeExecutor:
    allowed: bool = True
    checks: list[tuple[str, str, dict[str, Any]]] = field(
        default_factory=lambda: list[tuple[str, str, dict[str, Any]]]()
    )
    runs: list[tuple[str, str, str]] = field(default_factory=lambda: list[tuple[str, str, str]]())

    async def check(self, incident_id: str, action: str, params: dict[str, Any]) -> Any:
        from app.triage.contracts import CheckResult

        self.checks.append((incident_id, action, params))
        return CheckResult(allowed=self.allowed, reasons=[] if self.allowed else ["cooldown"])

    async def run(self, proposal_id: str, proposal_hash: str, approval_id: str) -> Any:
        from datetime import UTC, datetime

        from app.triage.contracts import ActionResult

        self.runs.append((proposal_id, proposal_hash, approval_id))
        now = datetime.now(UTC)
        return ActionResult(
            status="succeeded", details={"dry_run": True}, started_at=now, finished_at=now, dry_run=True
        )

    async def health(self) -> dict[str, Any]:
        return {"ok": True}
