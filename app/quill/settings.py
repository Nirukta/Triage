"""Quill's own settings (spec section 3)."""

from __future__ import annotations

from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.common.settings import settings_config


class QuillSettings(BaseSettings):
    model_config = settings_config()

    quill_github_client_id: str | None = None
    quill_github_client_secret: str | None = None
    session_secret_quill: SecretStr | None = None
    # Playwright and scripted checks sign in without GitHub; refused when ENV=prod.
    auth_test_hook: bool = False

    # Rate limits (spec section 7)
    questions_per_hour: int = 30
    tokens_per_day: int = 200_000
    demo_questions_per_day: int = 20
    # The shared demo account used by loadgen (never a demo visitor, no per-user limits). GitHub
    # logins cannot contain "_", so no OAuth sign-in can ever map to this account.
    quill_demo_account: str = "quill_loadgen"
