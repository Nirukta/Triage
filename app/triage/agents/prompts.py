"""Versioned prompt files (`app/triage/prompts/*.yaml`, spec section 9).

Each file has `version`, `model_alias`, `system`, `few_shot` (list of `{user, assistant}`) and
`output_schema` (a model name). The shared rules in `_rules.yaml` are appended to every system
prompt. `prompt_version` (`<name>@v<version>.r<rules version>`) is recorded on every LLM call and
on the incident, so replay results can be tied to exact prompt text.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
REQUIRED = (
    "orchestrator_plan",
    "orchestrator_assess",
    "orchestrator_conclude",
    "telemetry",
    "changes",
    "validator",
    "verify",
    "postmortem",
    "single_agent",
)


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    model_alias: str
    system: str
    few_shot: tuple[tuple[str, str], ...]
    output_schema: str

    @property
    def prompt_version(self) -> str:
        return f"{self.name}@v{self.version}.r{_rules()[0]}"


@cache
def _rules() -> tuple[int, str]:
    data: dict[str, Any] = yaml.safe_load((PROMPT_DIR / "_rules.yaml").read_text(encoding="utf-8"))
    return int(data["version"]), str(data["text"]).strip()


@cache
def load(name: str) -> Prompt:
    data: dict[str, Any] = yaml.safe_load((PROMPT_DIR / f"{name}.yaml").read_text(encoding="utf-8"))
    raw_shots: list[dict[str, Any]] = list(data.get("few_shot") or [])
    shots = tuple((str(s["user"]).strip(), str(s["assistant"]).strip()) for s in raw_shots)
    return Prompt(
        name=name,
        version=int(data["version"]),
        model_alias=str(data["model_alias"]),
        system=f"{str(data['system']).strip()}\n\n{_rules()[1]}",
        few_shot=shots,
        output_schema=str(data["output_schema"]),
    )


def versions() -> dict[str, str]:
    return {name: load(name).prompt_version for name in REQUIRED}
