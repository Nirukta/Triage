"""SEC-09: session cookies are httpOnly, Secure and SameSite=Lax; state-changing requests need the CSRF header."""

from __future__ import annotations

from http.cookies import SimpleCookie

import pytest
from fastapi import Request, Response

from app.common.auth.csrf import HEADER, check_csrf
from app.common.auth.sessions import SessionCodec
from app.common.errors import Forbidden

SECRET = "s" * 48


def cookies_set(response: Response) -> dict[str, str]:
    """Raw Set-Cookie header per cookie name (attributes included), lower-cased."""
    out: dict[str, str] = {}
    for key, value in response.raw_headers:
        if key.decode().lower() == "set-cookie":
            header = value.decode()
            out[header.split("=", 1)[0]] = header.lower()
    return out


def request(
    method: str, cookies: dict[str, str] | None = None, headers: dict[str, str] | None = None
) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if cookies:
        jar = SimpleCookie()
        for k, v in cookies.items():
            jar[k] = v
        raw.append((b"cookie", "; ".join(f"{k}={m.value}" for k, m in jar.items()).encode()))
    return Request({"type": "http", "method": method, "path": "/api/x", "headers": raw, "query_string": b""})


@pytest.mark.parametrize("app", ["triage", "quill"])
def test_login_cookies_have_the_required_flags(app: str) -> None:
    codec = SessionCodec(app, SECRET, secure=True)
    response = Response()
    codec.login(response, "user-1")
    cookies = cookies_set(response)
    session = cookies[codec.session_cookie]
    csrf = cookies[codec.csrf_cookie]
    for header in (session, csrf):
        assert "secure" in header
        assert "samesite=lax" in header
        assert "path=/" in header
    assert "httponly" in session
    # The CSRF cookie is read by the frontend and echoed in the header, so it cannot be httpOnly.
    assert "httponly" not in csrf


def test_session_round_trip_and_tampering() -> None:
    codec = SessionCodec("triage", SECRET, secure=True)
    session, csrf = codec.issue("user-1")
    assert csrf
    assert codec.user_id(request("GET", {codec.session_cookie: session})) == "user-1"
    tampered = session[:-2] + ("A" if session[-2] != "A" else "B") + session[-1]
    assert codec.user_id(request("GET", {codec.session_cookie: tampered})) is None
    other = SessionCodec("triage", "t" * 48, secure=True)
    assert other.user_id(request("GET", {codec.session_cookie: session})) is None
    # A Quill session is not a Triage session.
    quill = SessionCodec("quill", SECRET, secure=True)
    assert quill.user_id(request("GET", {quill.session_cookie: session})) != "user-1"


def test_logout_clears_both_cookies() -> None:
    codec = SessionCodec("triage", SECRET, secure=True)
    response = Response()
    codec.logout(response)
    cookies = cookies_set(response)
    assert codec.session_cookie in cookies and codec.csrf_cookie in cookies
    assert all("max-age=0" in c or "expires=" in c for c in cookies.values())


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_state_changing_requests_need_a_matching_csrf_header(method: str) -> None:
    codec = SessionCodec("triage", SECRET, secure=True)
    _, csrf = codec.issue("user-1")
    with pytest.raises(Forbidden):
        check_csrf(request(method, {codec.csrf_cookie: csrf}), codec)
    with pytest.raises(Forbidden):
        check_csrf(request(method, {codec.csrf_cookie: csrf}, {HEADER: csrf + "x"}), codec)
    with pytest.raises(Forbidden):
        check_csrf(request(method, None, {HEADER: csrf}), codec)
    check_csrf(request(method, {codec.csrf_cookie: csrf}, {HEADER: csrf}), codec)


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_safe_methods_skip_the_csrf_check(method: str) -> None:
    check_csrf(request(method), SessionCodec("triage", SECRET, secure=True))
