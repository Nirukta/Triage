"""Triage's own settings (spec section 3). Write credentials are NOT here (executor only)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings

from app.common.settings import settings_config


class TriageSettings(BaseSettings):
    model_config = settings_config()

    triage_github_client_id: str | None = None
    triage_github_client_secret: str | None = None
    session_secret_triage: SecretStr | None = None
    triage_admin_github_login: str | None = None
    auth_test_hook: bool = False

    # Alert poller (Grafana-managed alerts, read-only token)
    grafana_api_url: str | None = None
    grafana_alerts_token: SecretStr | None = None

    # Agents (spec section 9)
    agent_mode: Literal["multi", "single"] = "multi"
    knowledge_enabled: bool = True
    summarise_enabled: bool = True
    validator_enabled: bool = True
    incident_token_budget: int = 150_000
    diagnosis_wall_clock_s: int = 480
    max_rounds: int = 3
    telemetry_tool_calls: int = 12
    changes_tool_calls: int = 10
    single_tool_calls: int = 22
    # Ablation A3: per-prompt model alias, e.g. {"telemetry": "triage-strong", "orchestrator": "triage-fast"}.
    # A key matches a prompt name (`orchestrator_plan`) or its family before the first `_` (`orchestrator`).
    agent_model_overrides: dict[str, Literal["triage-strong", "triage-fast"]] = Field(
        default_factory=lambda: dict[str, Literal["triage-strong", "triage-fast"]]()
    )
    # Evaluation: store every tool call in triage.tool_recordings for replay cassettes.
    eval_record: bool = False

    # Slack
    slack_bot_token: SecretStr | None = None
    slack_app_token: SecretStr | None = None
    slack_signing_secret: SecretStr | None = None
    slack_incidents_channel: str | None = None

    # Chaos runner (`chaos serve` on a laptop, reached through a tunnel); unset = not connected.
    chaos_runner_url: str | None = None
    chaos_runner_token: SecretStr | None = None

    # Grafana Tempo links in the UI ("Open trace")
    grafana_tempo_datasource_uid: str = "grafanacloud-traces"
