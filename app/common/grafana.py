"""Grafana annotations (spec section 12): deploys, config/flag changes and executor actions."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.common.logging import get_logger
from app.common.settings import settings_config

log = get_logger(__name__)


class GrafanaSettings(BaseSettings):
    model_config = settings_config()

    grafana_api_url: str | None = None
    grafana_sa_token: SecretStr | None = None


class Annotator:
    """Posts annotations; failures are logged, never raised (annotations are best effort)."""

    def __init__(
        self, settings: GrafanaSettings | None = None, http: httpx.AsyncClient | None = None
    ) -> None:
        self._settings = settings or GrafanaSettings()
        self._http = http
        self.posted: list[dict[str, object]] = []  # kept for tests and debugging

    @property
    def enabled(self) -> bool:
        return bool(self._settings.grafana_api_url and self._settings.grafana_sa_token)

    async def annotate(self, text: str, tags: list[str], at: datetime | None = None) -> None:
        body: dict[str, object] = {
            "text": text,
            "tags": tags,
            "time": int((at or datetime.now(UTC)).timestamp() * 1000),
        }
        self.posted.append(body)
        api_url, token = self._settings.grafana_api_url, self._settings.grafana_sa_token
        if not api_url or token is None:
            return
        url = api_url.rstrip("/") + "/api/annotations"
        headers = {"Authorization": f"Bearer {token.get_secret_value()}"}
        try:
            if self._http is not None:
                resp = await self._http.post(url, json=body, headers=headers, timeout=10)
            else:
                async with httpx.AsyncClient(timeout=10) as client:
                    resp = await client.post(url, json=body, headers=headers)
            if resp.status_code >= 300:
                log.warning("annotation_failed", status=resp.status_code, tags=tags)
        except httpx.HTTPError as exc:
            log.warning("annotation_failed", error_type=type(exc).__name__, tags=tags)
