"""GitHub OAuth (state + PKCE) and the shared auth endpoints (spec section 7).

Both apps mount `make_auth_router`: Triage at `/api/auth/*`, Quill at `/quill/api/auth/*`.

- GET  login     redirect to GitHub with state and a PKCE S256 challenge (kept in a signed cookie)
- GET  callback  exchange the code, upsert the user, set the session + csrf cookies, redirect
- POST logout    clear cookies
- GET  me        `{id, github_login, role, demo_mode}` or 401 (demo mode: 200 with `id: null`)
- POST test-login  only when ENV is dev/test AND AUTH_TEST_HOOK=true (Playwright, scripted checks)
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlparse

import httpx
from authlib.integrations.httpx_client import AsyncOAuth2Client
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from app.common.auth.csrf import check_csrf
from app.common.auth.sessions import SessionCodec
from app.common.errors import BadRequest, ConfigError, Forbidden, Unauthorized, UpstreamError
from app.common.logging import get_logger

log = get_logger(__name__)

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"  # noqa: S105 - a URL, not a secret
USER_URL = "https://api.github.com/user"
EMAILS_URL = "https://api.github.com/user/emails"


@dataclass(frozen=True)
class GitHubUser:
    github_login: str
    email: str | None


@dataclass(frozen=True)
class OAuthConfig:
    client_id: str | None
    client_secret: str | None
    redirect_uri: str  # <PUBLIC_URL><prefix>/callback


UpsertUser = Callable[[GitHubUser], Awaitable[str]]
LoadMe = Callable[[str], Awaitable[dict[str, Any] | None]]


class TestLogin(BaseModel):
    github_login: str


def _safe_next(next_path: str | None, default: str) -> str:
    """Only same-origin relative paths, so the callback is not an open redirect."""
    if not next_path or not next_path.startswith("/") or next_path.startswith("//"):
        return default
    if urlparse(next_path).netloc:
        return default
    return next_path


def _client(cfg: OAuthConfig, http: Any = None) -> Any:
    if not cfg.client_id or not cfg.client_secret:
        raise ConfigError("GitHub OAuth client ID/secret are not set for this app")
    kwargs: dict[str, Any] = {}
    if http is not None:
        kwargs["transport"] = http
    return AsyncOAuth2Client(
        cfg.client_id,
        cfg.client_secret,
        redirect_uri=cfg.redirect_uri,
        scope="read:user user:email",
        code_challenge_method="S256",
        **kwargs,
    )


async def fetch_github_user(access_token: str, transport: Any = None) -> GitHubUser:
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {access_token}"}
    async with httpx.AsyncClient(timeout=15, transport=transport) as http:
        resp = await http.get(USER_URL, headers=headers)
        if resp.status_code != 200:
            raise UpstreamError("GitHub user lookup failed", {"status": resp.status_code})
        body = cast(dict[str, Any], resp.json())
        email = cast(str | None, body.get("email"))
        if not email:
            emails = await http.get(EMAILS_URL, headers=headers)
            if emails.status_code == 200:
                rows = cast(list[dict[str, Any]], emails.json())
                primary = [e for e in rows if e.get("primary") and e.get("verified")]
                email = str(primary[0]["email"]) if primary else None
    return GitHubUser(github_login=str(body["login"]), email=email)


def make_auth_router(
    *,
    app_name: str,
    prefix: str,
    root_path: str,
    codec: SessionCodec,
    oauth: OAuthConfig,
    upsert_user: UpsertUser,
    load_me: LoadMe,
    demo_mode: bool,
    test_hook: bool,
    oauth_transport: Any = None,
) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=[f"{app_name}-auth"])

    @router.get("/login")
    async def login(next: str | None = None) -> Response:  # pyright: ignore[reportUnusedFunction]
        client = _client(oauth, oauth_transport)
        verifier = secrets.token_urlsafe(48)
        url, state = cast(
            tuple[str, str], client.create_authorization_url(AUTHORIZE_URL, code_verifier=verifier)
        )
        response = RedirectResponse(url, status_code=302)
        codec.set_oauth_state(response, state, verifier, _safe_next(next, root_path))
        return response

    @router.get("/callback")
    async def callback(  # pyright: ignore[reportUnusedFunction]
        request: Request, code: str | None = None, state: str | None = None
    ) -> Response:
        placeholder = Response()
        saved = codec.pop_oauth_state(request, placeholder)
        if not code or not state or saved is None or not secrets.compare_digest(state, saved["state"]):
            raise BadRequest("Invalid OAuth state; start the sign-in again")
        client = _client(oauth, oauth_transport)
        try:
            token = cast(
                dict[str, Any],
                await client.fetch_token(TOKEN_URL, code=code, code_verifier=saved["verifier"]),
            )
            user = await fetch_github_user(str(token["access_token"]), oauth_transport)
        except (UpstreamError, ConfigError):
            raise
        except Exception as exc:
            log.warning("oauth_failed", app=app_name, error_type=type(exc).__name__)
            raise UpstreamError("GitHub sign-in failed") from exc
        finally:
            await client.aclose()
        user_id = await upsert_user(user)
        response = RedirectResponse(saved["next"], status_code=302)
        codec.logout(response)
        response.delete_cookie(codec.oauth_cookie, path="/")
        codec.login(response, user_id)
        log.info("login", app=app_name)
        return response

    @router.post("/logout", status_code=204)
    async def logout(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        check_csrf(request, codec)
        response = Response(status_code=204)
        codec.logout(response)
        return response

    @router.get("/me")
    async def me(request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        user_id = codec.user_id(request)
        body = await load_me(user_id) if user_id else None
        if body is None:
            if demo_mode:
                return JSONResponse({"id": None, "github_login": None, "role": None, "demo_mode": True})
            raise Unauthorized("Not signed in")
        return JSONResponse({**body, "demo_mode": demo_mode})

    if test_hook:

        @router.post("/test-login")
        async def test_login(body: TestLogin) -> Response:  # pyright: ignore[reportUnusedFunction]
            if not body.github_login.strip():
                raise Forbidden("github_login required")
            user_id = await upsert_user(GitHubUser(github_login=body.github_login.strip(), email=None))
            response = JSONResponse({"id": user_id})
            codec.login(response, user_id)
            return response

    return router
