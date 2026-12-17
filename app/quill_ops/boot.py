"""What changed between two starts of the service: version, settings, or nothing (spec section 8).

Settings edited on Render leave no trace in the app's own config history, so every start stores a
snapshot of them and compares it with the previous start. Only the names listed here are read. The
change records appear as incident evidence, which demo visitors can open, so credentials and
addresses are stored as "set" or nothing, never as values.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from dotenv import dotenv_values

from app.common.settings import ENV_FILE

# Settings whose values are safe to show.
VALUE_SETTINGS = (
    "ENV",
    "DEMO_MODE",
    "MEMORY_ALERT_MB",
    "LLM_MODEL_STRONG",
    "LLM_MODEL_FAST",
    "LLM_MODEL_QUILL_CHAT",
    "LLM_MODEL_FALLBACK",
    "LLM_MODEL_EMBED",
    "LLM_MODEL_EMBED_ALT",
    "LLM_MODEL_RERANK",
    "LLM_DAILY_REQUEST_BUDGETS",
    "LLM_REQUEST_OPTIONS",
    "LOADGEN_QUESTIONS_PER_HOUR",
    "LOADGEN_ENABLED",
    "TRIAGE_ACTIONS_ENABLED",
    "EXECUTOR_DRY_RUN",
    "AGENT_MODE",
    "KNOWLEDGE_ENABLED",
    "SUMMARISE_ENABLED",
    "VALIDATOR_ENABLED",
    "INCIDENT_TOKEN_BUDGET",
)
# Only whether these are set is recorded, so replacing one value with another is not visible.
PRESENCE_SETTINGS = (
    "PUBLIC_URL",
    "DATABASE_URL",
    "NVIDIA_API_KEY",
    "GROQ_API_KEY",
    "FALLBACK_BASE_URL",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_HEADERS",
    "GRAFANA_PROM_URL",
    "GRAFANA_PROM_USER",
    "GRAFANA_LOKI_URL",
    "GRAFANA_LOKI_USER",
    "GRAFANA_TEMPO_URL",
    "GRAFANA_TEMPO_USER",
    "GRAFANA_READ_TOKEN",
    "GRAFANA_API_URL",
    "GRAFANA_SA_TOKEN",
    "GRAFANA_ALERTS_TOKEN",
    "GITHUB_REPO",
    "GITHUB_READ_TOKEN",
)
SET = "set"
ENV_PREFIX = "env:"


@dataclass(frozen=True)
class SettingChange:
    name: str
    old: str | None
    new: str | None


def current_environment() -> dict[str, str]:
    """The process environment, over the local `.env` when there is one."""
    file_values = dotenv_values(ENV_FILE) if ENV_FILE else {}
    merged = {k.upper(): v for k, v in file_values.items() if v is not None}
    merged.update({k.upper(): v for k, v in os.environ.items()})
    return merged


def settings_snapshot(env: Mapping[str, str]) -> dict[str, str]:
    out = {name: env[name].strip() for name in VALUE_SETTINGS if env.get(name, "").strip()}
    out.update({name: SET for name in PRESENCE_SETTINGS if env.get(name, "").strip()})
    return out


def diff_settings(old: Mapping[str, str] | None, new: Mapping[str, str]) -> list[SettingChange]:
    """Changed settings by name; nothing when the previous start stored no snapshot."""
    if old is None:
        return []
    return [
        SettingChange(name, old.get(name), new.get(name))
        for name in sorted({*old, *new})
        if old.get(name) != new.get(name)
    ]


def start_reason(
    previous: Mapping[str, Any] | None,
    *,
    deploy_sha: str,
    instance: str | None,
    changes: list[SettingChange],
    previous_stopped: bool,
) -> str:
    """One sentence on why this start happened, from what differs since the previous one."""
    if previous is None:
        return "first recorded start"
    causes: list[str] = []
    if previous.get("deploy_sha") != deploy_sha:
        causes.append("a new version was deployed")
    if changes:
        causes.append(f"settings were changed on the host ({', '.join(c.name for c in changes)})")
    if causes:
        return " and ".join(causes)
    if instance and previous.get("instance") == instance:
        if previous_stopped:
            return "restarted in place after a clean stop; same version and settings"
        return (
            "restarted in place and the previous process never recorded a stop: "
            "it crashed or was killed (for example out of memory)"
        )
    if previous.get("settings") is None:
        return "same version; the previous start did not record its settings"
    return (
        "same version and recorded settings on a new instance: a manual redeploy or restart, a replaced "
        "secret value, or the host moved the service"
    )
