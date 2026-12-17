"""LLM calls for the agent roles: structured outputs, tool-calling turns, accounting, spans.

Structured outputs: the NVIDIA-hosted reasoning models degenerate in strict JSON-schema mode
(output loops on whitespace), so roles use JSON-object mode with the Pydantic schema in the system
prompt, then validate with Pydantic; on failure the error is appended and the call retried once
(spec section 9, "Structured outputs"; ADR 0008). Every call adds its tokens to the incident's
budget and runs inside an `agent.llm/<role>` span.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar

from opentelemetry import trace
from pydantic import BaseModel, ValidationError

from app.common.llm import ChatResult, LLMClient
from app.common.logging import get_logger
from app.triage.agents.budget import BudgetTracker
from app.triage.agents.prompts import Prompt
from app.triage.events import Agent, StepEmitter

log = get_logger(__name__)
tracer = trace.get_tracer("app.triage.agents")

T = TypeVar("T", bound=BaseModel)
MAX_OUTPUT_TOKENS = 8000
JSON_OBJECT = {"type": "json_object"}
FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class StructuredOutputError(Exception):
    pass


def extract_json(content: str) -> str:
    """The JSON object in a reply (tolerates code fences and text around the object)."""
    text = FENCE.sub("", content.strip())
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    return text[start : end + 1]


def schema_text(model: type[BaseModel]) -> str:
    return json.dumps(model.model_json_schema(), separators=(",", ":"))


def system_message(prompt: Prompt, output_model: type[BaseModel] | None) -> dict[str, str]:
    content = prompt.system
    if output_model is not None:
        content += (
            f"\n\n## Output format\nReply with one JSON object that validates against this JSON schema "
            f"({output_model.__name__}):\n{schema_text(output_model)}"
        )
    return {"role": "system", "content": content}


def few_shot_messages(prompt: Prompt) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for user, assistant in prompt.few_shot:
        out.append({"role": "user", "content": f"[Example]\n{user}"})
        out.append({"role": "assistant", "content": assistant})
    return out


class AgentLLM:
    def __init__(
        self,
        llm: LLMClient,
        tracker: BudgetTracker,
        emitter: StepEmitter | None,
        overrides: Mapping[str, str] | None = None,
    ) -> None:
        self.llm = llm
        self.tracker = tracker
        self.emitter = emitter
        self.overrides = dict(overrides or {})

    def alias_for(self, prompt: Prompt) -> str:
        """The prompt's alias unless ablation A3 overrides it by prompt name or family."""
        family = prompt.name.split("_", 1)[0]
        return self.overrides.get(prompt.name) or self.overrides.get(family) or prompt.model_alias

    async def call(
        self,
        prompt: Prompt,
        messages: Sequence[Mapping[str, Any]],
        *,
        role: str,
        tools: Sequence[Mapping[str, Any]] | None = None,
        json_mode: bool = False,
        alias: str | None = None,
    ) -> ChatResult:
        with tracer.start_as_current_span(f"agent.llm/{role}") as span:
            span.set_attributes({"prompt_name": prompt.name, "prompt_version": prompt.prompt_version})
            result = await self.llm.chat(
                alias or self.alias_for(prompt),
                messages,
                feature="triage",
                prompt_version=prompt.prompt_version,
                max_tokens=MAX_OUTPUT_TOKENS,
                temperature=0.2,
                response_format=JSON_OBJECT if json_mode and not tools else None,
                tools=tools,
                timeout_s=120,
            )
            span.set_attributes({"tokens_in": result.tokens_in, "tokens_out": result.tokens_out})
        await self.tracker.add(result.tokens_in + result.tokens_out, result.cost_usd)
        return result

    async def structured(
        self,
        prompt: Prompt,
        user: str,
        output_model: type[T],
        *,
        role: str,
        incident_id: str,
        agent: Agent = "orchestrator",
        history: Sequence[Mapping[str, Any]] = (),
        alias: str | None = None,
        parse: Callable[[str], T] | None = None,
    ) -> T | None:
        """One structured call with one retry; `None` (and an `error` step) on second failure.

        `parse` replaces strict validation of the reply; it raises `ValueError` to ask again.
        """
        messages: list[Mapping[str, Any]] = [
            system_message(prompt, output_model),
            *few_shot_messages(prompt),
            *history,
            {"role": "user", "content": user},
        ]
        error = ""
        for attempt in (1, 2):
            result = await self.call(prompt, messages, role=role, json_mode=True, alias=alias)
            try:
                if parse is not None:
                    return parse(result.content)
                return output_model.model_validate_json(extract_json(result.content))
            except (ValidationError, ValueError) as exc:
                error = str(exc)[:1500]
                log.warning(
                    "structured_output_invalid", role=role, attempt=attempt, error_type=type(exc).__name__
                )
                messages = [
                    *messages,
                    {"role": "assistant", "content": result.content[:4000]},
                    {
                        "role": "user",
                        "content": f"Your reply did not validate against the schema: {error}\n"
                        "Reply again with only the corrected JSON object.",
                    },
                ]
        if self.emitter is not None:
            await self.emitter.emit(
                incident_id,
                agent,
                "error",
                {"role": role, "error": "structured_output_invalid", "detail": error[:500]},
            )
        return None
