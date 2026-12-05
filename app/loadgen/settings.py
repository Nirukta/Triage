"""Loadgen switch. Off by default so a laptop never spends LLM quota by accident; Render sets
`LOADGEN_ENABLED=true`. The pace is `LOADGEN_QUESTIONS_PER_HOUR` (LLMSettings, default 30)."""

from __future__ import annotations

from pydantic_settings import BaseSettings

from app.common.settings import settings_config


class LoadgenSettings(BaseSettings):
    model_config = settings_config()

    loadgen_enabled: bool = False
