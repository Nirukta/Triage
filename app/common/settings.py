"""Shared settings loaded from environment variables (spec section 3).

Each module (`app/quill`, `app/triage/...`) defines its own settings class for its own
variables. Write credentials (`GITHUB_DEPLOY_TOKEN`, `RENDER_API_KEY`, `QUILL_OPS_WRITE_TOKEN`,
`QUILL_ADMIN_TOKEN`) are read ONLY by `app/triage/executor/settings.py`, never here.
Values are never hard-coded: anything a code path needs but is missing raises a clear error at
use time.
"""

from __future__ import annotations

import os
import subprocess
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"


def detect_deploy_sha() -> str:
    """Render sets RENDER_GIT_COMMIT; locally fall back to `git rev-parse HEAD`, then "dev"."""
    sha = os.environ.get("RENDER_GIT_COMMIT")
    if sha:
        return sha
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return "dev"
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "dev"


class ServiceSettings(BaseSettings):
    """Fields the whole process reads."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    env: Literal["dev", "test", "prod"] = "dev"
    # DEPLOY_SHA overrides; otherwise Render's RENDER_GIT_COMMIT or the local git HEAD.
    deploy_sha: str = Field(default_factory=detect_deploy_sha)
    # OAuth callbacks, Slack links, loadgen target. https://<service>.onrender.com on Render.
    public_url: str = "http://localhost:8000"
    demo_mode: bool = False
    memory_alert_mb: int = 420
    # Grafana Cloud OTLP gateway, e.g. https://otlp-gateway-<region>.grafana.net/otlp, and its
    # header "Authorization=Basic <base64(instance_id:write_token)>" (spec section 3).
    # Unset endpoint = no export.
    otel_exporter_otlp_endpoint: str | None = None
    otel_exporter_otlp_headers: SecretStr | None = None


class DatabaseSettings(BaseSettings):
    """One Supabase database with `quill` and `triage` schemas (spec section 16)."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Supabase session-mode pooler string (IPv4; keeps advisory locks and prepared statements).
    database_url: SecretStr | None = None


class LLMSettings(BaseSettings):
    """Provider keys and the model behind each alias.

    Model IDs are plain provider model names (e.g. `mistralai/mistral-large-4-1t-a52b`).
    `fallback-chat` is served by Groq at `FALLBACK_BASE_URL`; every other alias, including the
    embedding and reranking models, by NVIDIA.
    """

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    nvidia_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    # Scenario S07 deploys a build whose default points at a wrong host.
    fallback_base_url: str = GROQ_BASE_URL

    llm_model_strong: str | None = None
    llm_model_fast: str | None = None
    llm_model_quill_chat: str | None = None
    llm_model_fallback: str | None = None
    llm_model_embed: str | None = None
    llm_model_embed_alt: str | None = None  # same dimension as llm_model_embed (scenario S13)
    llm_model_rerank: str | None = None

    # JSON object {alias: max requests per UTC day}; aliases absent from it are unlimited.
    llm_daily_request_budgets: dict[str, int] = Field(default_factory=dict)
    loadgen_questions_per_hour: int = 30
