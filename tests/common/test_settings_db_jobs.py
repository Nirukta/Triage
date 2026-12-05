"""Settings, database URL handling and the job queue's pure parts.

The queue's SQL runs against real Postgres in the Testcontainers integration tests (CI).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import SecretStr

from app.common import settings as settings_module
from app.common.db import database_url
from app.common.errors import ConfigError
from app.common.jobs import retry_delay
from app.common.settings import DatabaseSettings, ServiceSettings


def test_deploy_sha_comes_from_render(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEPLOY_SHA", raising=False)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "abc123")
    assert ServiceSettings().deploy_sha == "abc123"


def test_deploy_sha_env_overrides_render(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RENDER_GIT_COMMIT", "abc123")
    monkeypatch.setenv("DEPLOY_SHA", "pinned")
    assert ServiceSettings().deploy_sha == "pinned"


def test_deploy_sha_falls_back_to_dev_without_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEPLOY_SHA", raising=False)
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)

    def no_git(*_args: object, **_kwargs: object) -> object:
        raise OSError("git not installed")

    monkeypatch.setattr(settings_module.subprocess, "run", no_git)
    assert ServiceSettings().deploy_sha == "dev"


def test_public_url_defaults_to_local_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    assert ServiceSettings().public_url == "http://localhost:8000"


def test_supabase_url_gets_the_asyncpg_driver() -> None:
    raw = "postgresql://postgres.abc:pw@aws-0-ap-southeast-1.pooler.supabase.com:5432/postgres"
    url = database_url(DatabaseSettings(database_url=SecretStr(raw)))
    assert url.drivername == "postgresql+asyncpg"
    assert url.host == "aws-0-ap-southeast-1.pooler.supabase.com"
    assert url.password == "pw"


def test_missing_database_url_names_the_variable() -> None:
    with pytest.raises(ConfigError, match="DATABASE_URL is not set"):
        database_url(DatabaseSettings(database_url=None))


def test_non_postgres_url_is_rejected() -> None:
    with pytest.raises(ConfigError, match=r"postgresql://"):
        database_url(DatabaseSettings(database_url=SecretStr("mysql://u:p@h/db")))


def test_job_retry_delay_doubles_and_caps() -> None:
    assert [retry_delay(n) for n in (1, 2, 3)] == [
        timedelta(seconds=10),
        timedelta(seconds=20),
        timedelta(seconds=40),
    ]
    assert retry_delay(20) == timedelta(seconds=600)
