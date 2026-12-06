"""Chaos CLI settings (the same `.env` as the app; see `.env.example`, section "chaos CLI")."""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.common.settings import settings_config

ROOT = Path(__file__).resolve().parents[1]


class ChaosSettings(BaseSettings):
    model_config = settings_config()

    chaos_allowed: bool = False
    chaos_target_url: str = "http://localhost:8000"
    chaos_database_url: SecretStr | None = None
    chaos_manifest_dir: Path = ROOT / "chaos" / "manifests"
    chaos_runner_token: SecretStr | None = None

    quill_ops_chaos_token: SecretStr | None = None
    quill_ops_write_token: SecretStr | None = None
    quill_admin_token: SecretStr | None = None

    github_repo: str | None = None
    github_deploy_token: SecretStr | None = None

    render_api_key: SecretStr | None = None
    render_service_id: str | None = None

    grafana_prom_url: str | None = None
    grafana_prom_user: str | None = None
    grafana_read_token: SecretStr | None = None


def value(secret: SecretStr | None) -> str | None:
    return secret.get_secret_value() if secret is not None else None
