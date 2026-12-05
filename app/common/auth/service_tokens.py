"""Bearer tokens between modules and from outside callers (chaos CLI, CI, tests).

Only SHA-256 digests are kept here, never the tokens themselves. Read-class tokens come from this
module's own settings; write-class digests (QUILL_OPS_WRITE_TOKEN, QUILL_ADMIN_TOKEN) are handed in
by `app/main.py` from the executor's settings, so no module but the executor reads write
credentials (SEC-01). The chaos token is never set on Render: Render holds only its digest,
`QUILL_OPS_CHAOS_TOKEN_SHA256` (print it with `chaos token-hash`).
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Literal

from fastapi import Request
from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.common.settings import settings_config

TokenKind = Literal["ops_read", "ops_write", "quill_admin", "ops_chaos", "alert_intake", "detector"]


class ServiceTokenSettings(BaseSettings):
    model_config = settings_config()

    quill_ops_read_token: SecretStr | None = None
    alert_intake_token: SecretStr | None = None
    detector_token: SecretStr | None = None
    quill_ops_chaos_token_sha256: str | None = None


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ServiceTokens:
    def __init__(self, digests: dict[str, str | None]) -> None:
        self._digests = {k: v for k, v in digests.items() if v}

    @classmethod
    def from_settings(
        cls, settings: ServiceTokenSettings, *, ops_write_sha256: str | None, quill_admin_sha256: str | None
    ) -> ServiceTokens:
        def d(secret: SecretStr | None) -> str | None:
            return digest(secret.get_secret_value()) if secret else None

        return cls(
            {
                "ops_read": d(settings.quill_ops_read_token),
                "alert_intake": d(settings.alert_intake_token),
                "detector": d(settings.detector_token),
                "ops_chaos": settings.quill_ops_chaos_token_sha256,
                "ops_write": ops_write_sha256,
                "quill_admin": quill_admin_sha256,
            }
        )

    def verify(self, kind: TokenKind, presented: str | None) -> bool:
        expected = self._digests.get(kind)
        if not expected or not presented:
            return False
        return hmac.compare_digest(expected, digest(presented))

    def accepts(self, kinds: tuple[TokenKind, ...], presented: str | None) -> bool:
        return any(self.verify(k, presented) for k in kinds)


def bearer(request: Request) -> str | None:
    header = request.headers.get("Authorization") or ""
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None
