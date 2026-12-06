"""Signed-cookie sessions (itsdangerous).

Both apps share one origin, so cookies are named per app: `<app>_session` (httpOnly, Secure,
SameSite=Lax, 7 days) and `<app>_csrf` (readable by the frontend, sent back as `X-CSRF-Token`).
"""

from __future__ import annotations

import secrets
from typing import Any, cast

from fastapi import Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

SESSION_MAX_AGE_S = 7 * 24 * 3600
OAUTH_MAX_AGE_S = 600


class SessionCodec:
    def __init__(self, app: str, secret: str, *, secure: bool = True) -> None:
        if len(secret) < 32:
            raise ValueError(f"SESSION_SECRET_{app.upper()} must be at least 32 characters")
        self.app = app
        self.secure = secure
        self.session_cookie = f"{app}_session"
        self.csrf_cookie = f"{app}_csrf"
        self.oauth_cookie = f"{app}_oauth"
        self._serializer = URLSafeTimedSerializer(secret, salt=f"{app}-session")
        self._oauth_serializer = URLSafeTimedSerializer(secret, salt=f"{app}-oauth")

    # ------------------------------------------------------------ session
    def user_id(self, request: Request) -> str | None:
        raw = request.cookies.get(self.session_cookie)
        if not raw:
            return None
        try:
            data: Any = self._serializer.loads(raw, max_age=SESSION_MAX_AGE_S)
        except BadSignature:
            return None
        if not isinstance(data, dict):
            return None
        uid = cast(dict[str, Any], data).get("uid")
        return str(uid) if uid else None

    def issue(self, user_id: str) -> tuple[str, str]:
        """A signed session value and a fresh CSRF token, for in-process clients (loadgen)."""
        return str(self._serializer.dumps({"uid": user_id})), secrets.token_urlsafe(32)

    def login(self, response: Response, user_id: str) -> str:
        """Set the session and csrf cookies; returns the csrf token."""
        session, csrf = self.issue(user_id)
        response.set_cookie(
            self.session_cookie,
            session,
            max_age=SESSION_MAX_AGE_S,
            httponly=True,
            secure=self.secure,
            samesite="lax",
            path="/",
        )
        response.set_cookie(
            self.csrf_cookie,
            csrf,
            max_age=SESSION_MAX_AGE_S,
            httponly=False,
            secure=self.secure,
            samesite="lax",
            path="/",
        )
        return csrf

    def logout(self, response: Response) -> None:
        for name in (self.session_cookie, self.csrf_cookie):
            response.delete_cookie(
                name, path="/", secure=self.secure, httponly=name == self.session_cookie, samesite="lax"
            )

    # ------------------------------------------------------------ oauth round trip
    def set_oauth_state(self, response: Response, state: str, verifier: str, next_path: str) -> None:
        response.set_cookie(
            self.oauth_cookie,
            self._oauth_serializer.dumps({"s": state, "v": verifier, "n": next_path}),
            max_age=OAUTH_MAX_AGE_S,
            httponly=True,
            secure=self.secure,
            samesite="lax",
            path="/",
        )

    def pop_oauth_state(self, request: Request, response: Response) -> dict[str, str] | None:
        raw = request.cookies.get(self.oauth_cookie)
        response.delete_cookie(self.oauth_cookie, path="/")
        if not raw:
            return None
        try:
            data: Any = self._oauth_serializer.loads(raw, max_age=OAUTH_MAX_AGE_S)
        except BadSignature:
            return None
        return {"state": str(data["s"]), "verifier": str(data["v"]), "next": str(data["n"])}
