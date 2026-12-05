"""The executor's settings: the ONLY place that reads write credentials (spec section 3, SEC-01).

`QUILL_OPS_WRITE_TOKEN`, `QUILL_ADMIN_TOKEN`, `GITHUB_DEPLOY_TOKEN` and `RENDER_API_KEY` are
read here and nowhere else. An import-linter contract forbids agents, MCP servers, the Slack bot
and every other module except `app.main` (the composition root) from importing this package,
and `tests/security/test_credential_isolation.py` checks no other file names these variables.
"""

from __future__ import annotations

import hashlib

from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.common.settings import settings_config


class ExecutorSettings(BaseSettings):
    model_config = settings_config()

    quill_ops_write_token: SecretStr | None = None
    quill_admin_token: SecretStr | None = None
    github_deploy_token: SecretStr | None = None
    render_api_key: SecretStr | None = None
    render_service_id: str | None = None
    github_repo: str | None = None

    triage_actions_enabled: bool = False  # kill switch (env); the settings table has a second one
    executor_dry_run: bool = True

    def write_token_sha256(self) -> str | None:
        token = self.quill_ops_write_token
        return hashlib.sha256(token.get_secret_value().encode()).hexdigest() if token else None

    def admin_token_sha256(self) -> str | None:
        token = self.quill_admin_token
        return hashlib.sha256(token.get_secret_value().encode()).hexdigest() if token else None
